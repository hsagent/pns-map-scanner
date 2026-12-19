from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from pns_map_scanner.models import Player, PlayerFilter
from pns_map_scanner.storage import ForeignDatabaseError, LegacySchemaError, PlayerStore


_TIME = "2026-12-12T12:00:00+00:00"
_NOW_MS = int(datetime(2026, 12, 12, 12, tzinfo=timezone.utc).timestamp() * 1000)
_LEGACY_SCHEMA = """
CREATE TABLE players (
    player_name TEXT PRIMARY KEY, player_id INTEGER, union_id INTEGER,
    union_name TEXT, union_tag TEXT, server_id INTEGER, city_level INTEGER,
    last_coord_x INTEGER, last_coord_y INTEGER, shieldEnd INTEGER DEFAULT 0,
    hasShield BOOLEAN DEFAULT 0, hadFire BOOLEAN DEFAULT 0,
    last_seen_utc TEXT NOT NULL
);
"""


def _player(name: str = "Synthetic Alpha", **kwargs: object) -> Player:
    values = dict(player_name=name, server_id=10, city_level=20, x=100, y=200,
                  last_seen_utc=_TIME, source="synthetic")
    values.update(kwargs)
    return Player(**values)


class PlayerStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "scanner.db"
        self.store = PlayerStore(self.path)
        self.store.initialize()

    def test_initialization_and_settings_survive_reopen(self) -> None:
        self.store.initialize()
        self.store.set_setting("ui", {"name": "Тест", "enabled": True, "delay": 0.33})
        reopened = PlayerStore(self.path)
        reopened.initialize()
        self.assertEqual(reopened.get_setting("ui"),
                         {"name": "Тест", "enabled": True, "delay": 0.33})
        self.assertEqual(reopened.get_setting("absent", 5), 5)
        with self.assertRaises(ValueError):
            self.store.set_setting("bad", float("nan"))
        self.assertEqual(self.store.count_players(), 0)

    def test_constructor_does_not_create_destination(self) -> None:
        destination = self.root / "missing" / "own.db"
        PlayerStore(destination)
        self.assertFalse(destination.parent.exists())

    def test_refuses_foreign_databases_without_modifying_bytes_or_schema(self) -> None:
        schemas = [
            _LEGACY_SCHEMA,
            "CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT);"
            "CREATE TABLE matching_master_shifting(act_id INTEGER);",
        ]
        for index, schema in enumerate(schemas):
            with self.subTest(schema=index):
                path = self.root / f"foreign-{index}.db"
                with closing(sqlite3.connect(path)) as db, db:
                    db.executescript(schema)
                    expected_schema = db.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
                before = path.read_bytes()
                with self.assertRaises(ForeignDatabaseError):
                    PlayerStore(path).initialize()
                self.assertEqual(path.read_bytes(), before)
                self.assertFalse(Path(str(path) + "-wal").exists())
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    self.assertEqual(db.execute("PRAGMA application_id").fetchone()[0], 0)
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
                    self.assertEqual(db.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall(),
                                     expected_schema)

    def test_refuses_non_sqlite_file_without_overwriting(self) -> None:
        path = self.root / "document.db"
        path.write_bytes(b"This is not a SQLite database.")
        with self.assertRaises(ForeignDatabaseError):
            PlayerStore(path).initialize()
        self.assertEqual(path.read_bytes(), b"This is not a SQLite database.")

    def test_existing_empty_file_can_be_initialized(self) -> None:
        path = self.root / "empty.db"
        path.touch()
        store = PlayerStore(path)
        store.initialize()
        self.assertEqual(store.count_players(), 0)

    def test_imports_legacy_readonly_and_idempotently(self) -> None:
        source = self.root / "legacy with spaces.db"
        with closing(sqlite3.connect(source)) as db, db:
            db.executescript(_LEGACY_SCHEMA)
            db.executemany(
                "INSERT INTO players VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [("Тестовый %_ игрок", None, 0, None, "", 10, None, 0, 1,
                  _NOW_MS + 5000, 1, 0, _TIME),
                 ("Other Synthetic", 1234567890123456, 55, None, "AbC", 11, 25,
                  40, 50, 0, 0, 1, _TIME)],
            )
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        result = self.store.import_legacy(source)
        self.assertEqual((result.inserted, result.updated, result.skipped), (2, 0, 0))
        result = self.store.import_legacy(source)
        self.assertEqual((result.unchanged, self.store.count_players()), (2, 2))
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
        players = self.store.list_players(PlayerFilter(region=11))
        self.assertEqual(players[0].player_id, "1234567890123456")
        self.assertEqual(players[0].union_id, "55")
        self.assertEqual((players[0].x, players[0].y), (40, 50))
        self.assertTrue(players[0].observed_had_fire)
        self.assertIsNone(self.store.list_players(PlayerFilter(region=10))[0].city_level)

    def test_legacy_wrong_schema_and_missing_file_are_rejected(self) -> None:
        source = self.root / "minigamer.db"
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("CREATE TABLE settings(key TEXT PRIMARY KEY,value TEXT)")
        before = source.read_bytes()
        with self.assertRaises(LegacySchemaError):
            self.store.import_legacy(source)
        self.assertEqual(source.read_bytes(), before)
        missing = self.root / "does-not-exist.db"
        with self.assertRaises(LegacySchemaError):
            self.store.import_legacy(missing)
        self.assertFalse(missing.exists())
        with self.assertRaises(LegacySchemaError):
            self.store.import_legacy(self.path)

    def test_view_named_players_is_not_treated_as_trusted_legacy_table(self) -> None:
        source = self.root / "view.db"
        with closing(sqlite3.connect(source)) as db, db:
            db.executescript(_LEGACY_SCHEMA.replace("players", "underlying"))
            db.execute("CREATE VIEW players AS SELECT * FROM underlying")
        with self.assertRaises(LegacySchemaError):
            self.store.import_legacy(source)

    def test_stale_and_sparse_updates_preserve_known_fields(self) -> None:
        original = _player(player_id="100", union_id="50", union_tag="TAG",
                           shield_end_ms=_NOW_MS + 5000, observed_has_shield=True,
                           observed_had_fire=True)
        self.store.upsert_players([original])
        stale = replace(original, player_name="Old Name", city_level=1, x=5,
                        last_seen_utc="2026-12-11T23:00:00+00:00")
        self.assertEqual(self.store.upsert_players([stale]).unchanged, 1)
        sparse = _player(player_id="100", city_level=None, x=None, y=0,
                         union_tag=None, observed_had_fire=False,
                         last_seen_utc="2026-12-12T13:00:00+00:00")
        self.assertEqual(self.store.upsert_players([sparse]).updated, 1)
        stored = self.store.list_players()[0]
        self.assertEqual((stored.city_level, stored.x, stored.y), (20, 100, 0))
        self.assertEqual(stored.union_tag, "TAG")
        self.assertEqual(stored.shield_end_ms, _NOW_MS + 5000)
        self.assertIs(stored.observed_had_fire, False)
        self.assertEqual(stored.player_name, original.player_name)

    def test_real_id_renames_keep_key_and_regions_are_separate(self) -> None:
        self.store.upsert_players([_player(player_id="100")])
        key = self.store.list_players()[0].player_key
        self.store.upsert_players([_player("Renamed", player_id="100", source="live",
                                         last_seen_utc="2026-12-12T13:00:00Z")])
        self.assertEqual(self.store.list_players()[0].player_key, key)
        self.assertEqual(self.store.list_players()[0].player_name, "Renamed")
        self.store.upsert_players([_player("Renamed", player_id="100", server_id=11)])
        self.assertEqual(self.store.count_players(), 2)

    def test_different_real_ids_with_same_name_never_merge(self) -> None:
        result = self.store.upsert_players([_player(player_id="100"), _player(player_id="101")])
        self.assertEqual(result.inserted, 2)
        self.assertEqual({p.player_id for p in self.store.list_players()}, {"100", "101"})
        # An ambiguous anonymous observation gets its own key, then is stable.
        self.assertEqual(self.store.upsert_players([_player()]).inserted, 1)
        self.assertEqual(self.store.upsert_players([_player()]).unchanged, 1)
        self.assertEqual(self.store.count_players(), 3)

    def test_anonymous_alias_can_be_promoted_but_not_cross_source_merged(self) -> None:
        self.store.upsert_players([_player()])
        key = self.store.list_players()[0].player_key
        self.assertEqual(self.store.upsert_players([_player(player_id="100")]).updated, 1)
        self.assertEqual(self.store.list_players()[0].player_key, key)
        self.assertEqual(self.store.upsert_players([_player(source="another_file")]).inserted, 1)
        self.assertEqual(self.store.upsert_players([_player(" synthetic alpha ")]).inserted, 1)

    def test_dates_compare_as_instants_and_not_local_text(self) -> None:
        self.store.upsert_players([_player(last_seen_utc="2026-12-12T15:00:00+03:00")])
        result = self.store.upsert_players([_player(city_level=21,
                                                    last_seen_utc="2026-12-12T12:30:00Z")])
        self.assertEqual(result.updated, 1)
        self.assertEqual(self.store.list_players()[0].city_level, 21)
        self.assertEqual(self.store.list_players()[0].last_seen_utc,
                         "2026-12-12T12:30:00.000000+00:00")

    def test_bad_observations_are_skipped_without_coercing_floats(self) -> None:
        records = [_player(""), _player(last_seen_utc="bad"), _player(x=1.5),
                   _player(observed_had_fire=2), _player(city_level=-1),
                   _player(player_id=True), _player(server_id=2**80), _player("Valid")]
        result = self.store.upsert_players(records)
        self.assertEqual((result.inserted, result.skipped, result.total), (1, 7, 8))

    def test_unexpected_iterator_failure_rolls_back_entire_batch(self) -> None:
        def broken():
            yield _player()
            raise RuntimeError("Synthetic input failure")
        with self.assertRaises(RuntimeError):
            self.store.upsert_players(broken())
        self.assertEqual(self.store.count_players(), 0)

    def test_unicode_search_casefold_and_sql_wildcards_are_literal(self) -> None:
        self.store.upsert_players([_player(r"Ёж_100%\Лес", union_tag="ТЕГ"),
                                   _player("Straße", union_tag="xyz"),
                                   _player("Synthetic normal", union_tag="X_")])
        self.assertEqual(self.store.count_players(PlayerFilter(name="ЁЖ")), 1)
        self.assertEqual(self.store.count_players(PlayerFilter(name="STRASSE")), 1)
        self.assertEqual(self.store.count_players(PlayerFilter(name="%")), 1)
        self.assertEqual(self.store.count_players(PlayerFilter(name="_")), 1)
        self.assertEqual(self.store.count_players(PlayerFilter(name="' OR 1=1 --")), 0)
        self.assertEqual(self.store.count_players(PlayerFilter(name="ЁЖ", case_sensitive=True)), 0)
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="тег,XYZ", alliance_mode="equals")), 2)
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="_", alliance_mode="contains")), 1)
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="тег,xyz", alliance_mode="excludes")), 1)

    def test_shield_filter_uses_milliseconds_and_ignores_stale_flag(self) -> None:
        self.store.upsert_players([
            _player("Active", shield_end_ms=_NOW_MS + 1, observed_has_shield=False),
            _player("Expired", shield_end_ms=_NOW_MS - 1, observed_has_shield=True),
            _player("Boundary", shield_end_ms=_NOW_MS, observed_has_shield=True),
            _player("Absent", shield_end_ms=0),
            _player("False unknown end", observed_has_shield=False),
            _player("Unknown"),
        ])
        names = lambda shield: {p.player_name for p in self.store.list_players(
            PlayerFilter(shield=shield), now_ms=_NOW_MS)}
        self.assertEqual(names("active"), {"Active"})
        self.assertEqual(names("expired"), {"Expired", "Boundary"})
        self.assertEqual(names("none"), {"Absent", "False unknown end"})
        self.assertEqual(len(names("all")), 6)

    def test_combined_region_level_fire_filters_and_pagination(self) -> None:
        self.store.upsert_players([
            _player("A", server_id=10, city_level=20, observed_had_fire=True),
            _player("B", server_id=10, city_level=21, observed_had_fire=False),
            _player("C", server_id=11, city_level=20, observed_had_fire=False),
            _player("D", city_level=None, observed_had_fire=None),
        ])
        filters = PlayerFilter(region=10, level_min=20, level_max=21, fire="no")
        self.assertEqual(self.store.count_players(filters), 1)
        self.assertEqual(self.store.list_players(filters)[0].player_name, "B")
        self.assertEqual([p.player_name for p in self.store.list_players(limit=2, offset=1)], ["B", "C"])
        self.assertEqual(self.store.count_players(PlayerFilter(fire="no")), 2)
        self.assertEqual(self.store.count_players(PlayerFilter(fire="yes")), 1)
        with self.assertRaises(ValueError):
            self.store.list_players(PlayerFilter(shield="bad"))
        with self.assertRaises(ValueError):
            self.store.list_players(limit=0)

    def test_delete_and_clear_remove_only_players_and_aliases(self) -> None:
        self.store.upsert_players([_player("A"), _player("B")])
        self.store.set_setting("keep", True)
        key = self.store.list_players()[0].player_key
        self.assertEqual(self.store.delete_players([key, key]), 1)
        self.assertEqual(self.store.count_players(), 1)
        self.assertEqual(self.store.upsert_players([_player("A")]).inserted, 1)
        self.assertEqual(self.store.clear(), 2)
        self.assertTrue(self.store.get_setting("keep"))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM scanner_aliases").fetchone()[0], 0)

    def test_import_legacy_also_imports_another_scanner_database_readonly(self) -> None:
        other_path = self.root / "other_players.db"
        other_store = PlayerStore(other_path)
        other_store.initialize()
        other_store.upsert_players([
            _player("ImportedAlpha", player_id="9001", union_tag="IMP", server_id=1037, city_level=33, source="live:worldmap"),
        ])
        before = hashlib.sha256(other_path.read_bytes()).hexdigest()
        result = self.store.import_legacy(other_path)
        self.assertEqual((result.inserted, result.updated, result.skipped), (1, 0, 0))
        self.assertEqual(hashlib.sha256(other_path.read_bytes()).hexdigest(), before)
        loaded = self.store.list_players()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].player_id, "9001")
        self.assertEqual(loaded[0].union_tag, "IMP")
        self.assertEqual(loaded[0].source, "live:worldmap")

    def test_rescan_clears_alliance_on_leave_and_replaces_stale_fields_on_switch(self) -> None:
        # Insert player in alliance OLD.
        self.store.upsert_players([
            _player("Nomad", player_id="700", union_id="50", union_name="Old Union", union_tag="OLD",
                    city_level=30, x=100, y=200, shield_end_ms=_NOW_MS + 60_000,
                    observed_has_shield=True, observed_had_fire=False,
                    last_seen_utc="2026-12-12T12:00:00+00:00"),
        ])
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="OLD")), 1)

        # Switch to a new alliance where union_name is omitted in live wire packet.
        res_switch = self.store.upsert_players([
            _player("Nomad", player_id="700", union_id="99", union_name=None, union_tag="NEW",
                    city_level=31, x=150, y=250,
                    last_seen_utc="2026-12-12T12:10:00+00:00"),
        ])
        self.assertEqual(res_switch.updated, 1)
        stored = self.store.list_players()[0]
        self.assertEqual((stored.union_id, stored.union_tag, stored.union_name), ("99", "NEW", None))
        self.assertEqual((stored.city_level, stored.x, stored.y), (31, 150, 250))
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="OLD")), 0)
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="NEW")), 1)

        # Leave alliance completely (unionId == 0 -> union_id="0"): clears all alliance fields.
        res_leave = self.store.upsert_players([
            _player("Nomad", player_id="700", union_id="0", union_name=None, union_tag=None,
                    shield_end_ms=0, observed_has_shield=False, observed_had_fire=True,
                    last_seen_utc="2026-12-12T12:20:00+00:00"),
        ])
        self.assertEqual(res_leave.updated, 1)
        stored = self.store.list_players()[0]
        self.assertEqual((stored.union_id, stored.union_tag, stored.union_name), (None, None, None))
        self.assertEqual(stored.shield_end_ms, 0)
        self.assertIs(stored.observed_has_shield, False)
        self.assertIs(stored.observed_had_fire, True)
        self.assertEqual(self.store.count_players(PlayerFilter(alliance="NEW")), 0)

        # Re-observing same no-alliance state with same timestamp is unchanged.
        res_same = self.store.upsert_players([
            _player("Nomad", player_id="700", union_id="0", union_name=None, union_tag=None,
                    shield_end_ms=0, observed_has_shield=False, observed_had_fire=True,
                    last_seen_utc="2026-12-12T12:20:00+00:00"),
        ])
        self.assertEqual(res_same.unchanged, 1)

        # Fresh insert with union_id="0" stores NULL alliance fields cleanly.
        self.store.upsert_players([
            _player("Solo", player_id="701", union_id="0", last_seen_utc="2026-12-12T12:30:00+00:00"),
        ])
        solo = next(p for p in self.store.list_players() if p.player_id == "701")
        self.assertEqual((solo.union_id, solo.union_tag, solo.union_name), (None, None, None))


if __name__ == "__main__":
    unittest.main()
