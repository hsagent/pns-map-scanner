"""Independent SQLite storage and a read-only adapter for the old players DB.

Identity is deliberately conservative: a real ID is unique *within a region*.
Rows without an ID are matched by exact (source, region, name) provenance.
Aliases may point at several keys, so two real IDs with the same name never
collapse. An anonymous row is promoted only when its alias is unambiguous.
Names retain their original Unicode and whitespace; casefold is search-only.
Original databases are never opened for writing, including when accidentally
selected as this application's destination.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time
from typing import Iterable, Iterator

from .models import ImportResult, Player, PlayerFilter


class StorageError(ValueError):
    """A storage operation could not safely be completed."""


class ForeignDatabaseError(StorageError):
    """The selected destination belongs to another application."""


class LegacySchemaError(StorageError):
    """The source has no supported players table."""


_APPLICATION_ID = 0x504E534D
_SCHEMA_VERSION = 1
_TABLES = {"scanner_meta", "scanner_players", "scanner_aliases", "scanner_settings"}
_COLUMNS = (
    "player_name", "player_id", "union_id", "union_name", "union_tag",
    "server_id", "city_level", "x", "y", "shield_end_ms",
    "observed_has_shield", "observed_had_fire", "last_seen_utc", "source",
)
_LEGACY_COLUMNS = (
    "player_name", "player_id", "union_id", "union_name", "union_tag",
    "server_id", "city_level", "last_coord_x", "last_coord_y",
    "shieldEnd", "hasShield", "hadFire", "last_seen_utc",
)


def _utc(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("An observation timestamp is required")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    # SQLite CURRENT_TIMESTAMP is UTC but has no explicit offset.
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _integer(value: object, *, minimum: int = 0) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("Expected an integer")
    if isinstance(value, str) and (not value or not value.isascii() or not value.isdecimal()):
        raise ValueError("Expected a decimal integer")
    number = int(value)
    if number < minimum or number > 9223372036854775807:
        raise ValueError("Integer outside supported range")
    return number


def _identifier(value: object, *, zero_is_unknown: bool = False) -> str | None:
    if value is None or value == "":
        return None
    number = _integer(value)
    return None if zero_is_unknown and number == 0 else str(number)


def _boolean(value: object) -> bool | None:
    if value is None:
        return None
    if isinstance(value, (int, bool)) and value in (0, 1):
        return bool(value)
    raise ValueError("Expected a boolean or 0/1")


def _normalize(player: Player) -> Player:
    if not isinstance(player, Player):
        raise ValueError("Expected a Player")
    if not isinstance(player.player_name, str) or not player.player_name.strip():
        raise ValueError("A player name is required")
    if not isinstance(player.source, str) or not player.source:
        raise ValueError("A source is required")
    for name in ("union_name", "union_tag"):
        value = getattr(player, name)
        if value is not None and not isinstance(value, str):
            raise ValueError("Expected text")
    return replace(
        player, player_key=None,
        player_id=_identifier(player.player_id, zero_is_unknown=True),
        union_id=_identifier(player.union_id),
        server_id=_integer(player.server_id),
        city_level=_integer(player.city_level), x=_integer(player.x), y=_integer(player.y),
        shield_end_ms=_integer(player.shield_end_ms),
        observed_has_shield=_boolean(player.observed_has_shield),
        observed_had_fire=_boolean(player.observed_had_fire),
        last_seen_utc=_utc(player.last_seen_utc),
    )


def _row_player(row: sqlite3.Row) -> Player:
    values = {name: row[name] for name in ("player_key", *_COLUMNS)}
    for name in ("observed_has_shield", "observed_had_fire"):
        if values[name] is not None:
            values[name] = bool(values[name])
    return Player(**values)


def _search_values(player: Player) -> tuple[str, str]:
    return player.player_name.casefold(), (player.union_tag or "").casefold()


class PlayerStore:
    """A connection-per-operation store; constructing it performs no I/O."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()

    @staticmethod
    def _check_identity(db: sqlite3.Connection, *, allow_empty: bool = False) -> bool:
        objects = db.execute(
            "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall()
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if not objects and app_id == 0 and version == 0 and allow_empty:
            return False
        tables = {name for kind, name in objects if kind == "table"}
        if app_id != _APPLICATION_ID or version != _SCHEMA_VERSION or tables != _TABLES:
            raise ForeignDatabaseError(
                "Выбрана чужая база. Укажите отдельный новый файл сканера."
            )
        if any(kind in ("view", "trigger") for kind, _ in objects):
            raise ForeignDatabaseError("Неподдерживаемая схема базы сканера")
        try:
            marker = db.execute(
                "SELECT value FROM scanner_meta WHERE key='format'"
            ).fetchone()
        except sqlite3.DatabaseError as exc:
            raise ForeignDatabaseError("Отсутствует идентификатор базы сканера") from exc
        if marker is None or marker[0] != "pns-map-scanner-v1":
            raise ForeignDatabaseError("Неизвестный формат базы сканера")
        return True

    def initialize(self) -> None:
        # Validate an existing destination with a read-only handle *before*
        # creating directories, setting PRAGMAs or opening a writable handle.
        if self.path.exists() and self.path.stat().st_size:
            try:
                with self._raw_connection(readonly=True) as db:
                    exists = self._check_identity(db, allow_empty=True)
                if exists:
                    return
            except sqlite3.DatabaseError as exc:
                raise ForeignDatabaseError("Файл не является базой сканера") from exc
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._raw_connection(readonly=False, create=True) as db:
            db.execute("BEGIN IMMEDIATE")
            if self._check_identity(db, allow_empty=True):
                return
            db.execute("CREATE TABLE scanner_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute(
                "CREATE TABLE scanner_players ("
                "player_key INTEGER PRIMARY KEY, player_name TEXT NOT NULL,"
                "player_id TEXT, union_id TEXT, union_name TEXT, union_tag TEXT,"
                "server_id INTEGER, city_level INTEGER, x INTEGER, y INTEGER,"
                "shield_end_ms INTEGER, observed_has_shield INTEGER, observed_had_fire INTEGER,"
                "last_seen_utc TEXT NOT NULL, source TEXT NOT NULL,"
                "name_fold TEXT NOT NULL, alliance_fold TEXT NOT NULL)"
            )
            db.execute(
                "CREATE UNIQUE INDEX scanner_players_identity "
                "ON scanner_players(COALESCE(server_id,-1),player_id) "
                "WHERE player_id IS NOT NULL"
            )
            for field in ("server_id", "city_level", "shield_end_ms", "union_tag"):
                db.execute(f"CREATE INDEX scanner_players_{field} ON scanner_players({field})")
            db.execute(
                "CREATE TABLE scanner_aliases (source TEXT NOT NULL, region_key INTEGER NOT NULL,"
                "player_name TEXT NOT NULL, player_key INTEGER NOT NULL "
                "REFERENCES scanner_players(player_key) ON DELETE CASCADE,"
                "PRIMARY KEY(source, region_key, player_name, player_key))"
            )
            db.execute("CREATE TABLE scanner_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL)")
            db.execute("INSERT INTO scanner_meta VALUES ('format','pns-map-scanner-v1')")
            db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
            db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")

    @contextmanager
    def _raw_connection(
        self, *, readonly: bool, create: bool = False
    ) -> Iterator[sqlite3.Connection]:
        mode = "ro" if readonly else ("rwc" if create else "rw")
        db = sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True, timeout=5.0)
        db.row_factory = sqlite3.Row
        try:
            if readonly:
                db.execute("PRAGMA query_only=ON")
            else:
                db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def _connection(self, *, readonly: bool) -> Iterator[sqlite3.Connection]:
        with self._raw_connection(readonly=readonly) as db:
            self._check_identity(db)
            yield db

    def close(self) -> None:
        """Connections are closed after every operation."""

    @staticmethod
    def _find_existing(db: sqlite3.Connection, player: Player) -> Player | None:
        if player.player_id is not None:
            row = db.execute(
                "SELECT * FROM scanner_players WHERE server_id IS ? AND player_id=?",
                (player.server_id, player.player_id),
            ).fetchone()
            if row is not None:
                return _row_player(row)
        rows = db.execute(
            "SELECT p.* FROM scanner_players p JOIN scanner_aliases a USING(player_key) "
            "WHERE a.source=? AND a.region_key=? AND a.player_name=?",
            (player.source, player.server_id if player.server_id is not None else -1, player.player_name),
        ).fetchall()
        candidates = [_row_player(row) for row in rows]
        if player.player_id is not None:
            # A real-ID conflict is never resolved by guessing from a name.
            return candidates[0] if len(candidates) == 1 and candidates[0].player_id is None else None
        anonymous = [candidate for candidate in candidates if candidate.player_id is None]
        if len(anonymous) == 1:
            return anonymous[0]
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    def _upsert(db: sqlite3.Connection, player: Player) -> str:
        no_alliance = player.union_id == "0"
        existing = PlayerStore._find_existing(db, player)
        if existing is not None:
            if player.last_seen_utc < existing.last_seen_utc:
                return "unchanged"
            updates = {
                field: getattr(player, field)
                for field in _COLUMNS
                if getattr(player, field) is not None
            }
            if no_alliance:
                updates["union_id"] = None
                updates["union_name"] = None
                updates["union_tag"] = None
            elif (
                player.union_id is not None
                and existing.union_id is not None
                and player.union_id != existing.union_id
            ):
                updates["union_name"] = player.union_name
                updates["union_tag"] = player.union_tag
            merged = replace(existing, **updates)
            if merged == existing:
                return "unchanged"
            values = [getattr(merged, field) for field in _COLUMNS]
            values.extend(_search_values(merged))
            values.append(existing.player_key)
            db.execute(
                "UPDATE scanner_players SET " +
                ",".join(field + "=?" for field in (*_COLUMNS, "name_fold", "alliance_fold")) +
                " WHERE player_key=?", values,
            )
            key = existing.player_key
            result = "updated"
        else:
            stored_player = (
                replace(player, union_id=None, union_name=None, union_tag=None)
                if no_alliance else player
            )
            values = [getattr(stored_player, field) for field in _COLUMNS]
            values.extend(_search_values(stored_player))
            cursor = db.execute(
                "INSERT INTO scanner_players (" +
                ",".join((*_COLUMNS, "name_fold", "alliance_fold")) +
                ") VALUES (" + ",".join("?" for _ in values) + ")", values,
            )
            key = cursor.lastrowid
            result = "inserted"
        db.execute(
            "INSERT OR IGNORE INTO scanner_aliases VALUES (?,?,?,?)",
            (player.source, player.server_id if player.server_id is not None else -1, player.player_name, key),
        )
        return result

    def upsert_players(self, players: Iterable[Player]) -> ImportResult:
        counts = dict(inserted=0, updated=0, unchanged=0, skipped=0)
        with self._connection(readonly=False) as db:
            db.execute("BEGIN IMMEDIATE")
            for item in players:
                try:
                    player = _normalize(item)
                except (TypeError, ValueError, OverflowError):
                    counts["skipped"] += 1
                    continue
                counts[self._upsert(db, player)] += 1
        return ImportResult(**counts)

    def import_legacy(self, sourcepath: str | Path) -> ImportResult:
        sourcepath = Path(sourcepath).expanduser().resolve()
        if os.path.normcase(str(sourcepath)) == os.path.normcase(str(self.path)):
            raise LegacySchemaError("Источник и база сканера должны быть разными файлами")
        try:
            source = sqlite3.connect(sourcepath.as_uri() + "?mode=ro", uri=True, timeout=5.0)
        except sqlite3.DatabaseError as exc:
            raise LegacySchemaError("Не удалось открыть исходную базу для чтения") from exc
        try:
            source.execute("PRAGMA query_only=ON")
            scanner_kind = source.execute(
                "SELECT type FROM sqlite_master WHERE name='scanner_players'"
            ).fetchone()
            scanner_columns = {row[1] for row in source.execute("PRAGMA table_info(scanner_players)")}
            if scanner_kind == ("table",) and set((*_COLUMNS, "source")).issubset(scanner_columns):
                select_cols = (*_COLUMNS, "source")
                def scanner_observations() -> Iterator[Player]:
                    for row in source.execute("SELECT " + ",".join(select_cols) + " FROM scanner_players"):
                        values = dict(zip(select_cols, row))
                        yield Player(**values)
                return self.upsert_players(scanner_observations())

            columns = {row[1] for row in source.execute("PRAGMA table_info(players)")}
            kind = source.execute("SELECT type FROM sqlite_master WHERE name='players'").fetchone()
            if kind != ("table",) or not set(_LEGACY_COLUMNS).issubset(columns):
                raise LegacySchemaError("В базе нет поддерживаемой таблицы players")
            provenance = "legacy:" + os.path.normcase(str(sourcepath))
            def observations() -> Iterator[Player]:
                for row in source.execute("SELECT " + ",".join(_LEGACY_COLUMNS) + " FROM players"):
                    values = dict(zip(_COLUMNS, row))
                    values["source"] = provenance
                    yield Player(**values)
            return self.upsert_players(observations())
        except sqlite3.DatabaseError as exc:
            raise LegacySchemaError("Ошибка чтения исходной базы игроков") from exc
        finally:
            source.close()

    @staticmethod
    def _where(filters: PlayerFilter, now_ms: int | None) -> tuple[str, list[object]]:
        if filters.alliance_mode not in ("contains", "equals", "excludes"):
            raise ValueError("Unknown alliance mode")
        if filters.shield not in ("all", "active", "none", "expired"):
            raise ValueError("Unknown shield filter")
        if filters.fire not in ("all", "yes", "no"):
            raise ValueError("Unknown fire filter")
        clauses: list[str] = []
        args: list[object] = []
        # instr is case-sensitive and treats SQL wildcard characters literally.
        if filters.name:
            field = "player_name" if filters.case_sensitive else "name_fold"
            clauses.append(f"instr({field},?)>0")
            args.append(filters.name if filters.case_sensitive else filters.name.casefold())
        if filters.alliance:
            field = "COALESCE(union_tag,'')" if filters.case_sensitive else "alliance_fold"
            tags = [tag.strip() for tag in filters.alliance.split(",") if tag.strip()]
            if not filters.case_sensitive:
                tags = [tag.casefold() for tag in tags]
            if tags:
                if filters.alliance_mode == "equals":
                    clauses.append("(" + " OR ".join(f"{field}=?" for _ in tags) + ")")
                else:
                    operator = "=0" if filters.alliance_mode == "excludes" else ">0"
                    joiner = " AND " if filters.alliance_mode == "excludes" else " OR "
                    clauses.append("(" + joiner.join(f"instr({field},?){operator}" for _ in tags) + ")")
                args.extend(tags)
        for attr, field, op in (("region", "server_id", "="),
                                ("level_min", "city_level", ">="),
                                ("level_max", "city_level", "<=")):
            value = _integer(getattr(filters, attr))
            if value is not None:
                clauses.append(field + op + "?")
                args.append(value)
        now = int(time.time() * 1000) if now_ms is None else _integer(now_ms)
        if filters.shield == "active":
            clauses.append("shield_end_ms>?")
            args.append(now)
        elif filters.shield == "expired":
            clauses.append("shield_end_ms>0 AND shield_end_ms<=?")
            args.append(now)
        elif filters.shield == "none":
            clauses.append("(shield_end_ms=0 OR (shield_end_ms IS NULL AND observed_has_shield=0))")
        if filters.fire != "all":
            clauses.append("observed_had_fire=?")
            args.append(1 if filters.fire == "yes" else 0)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    def list_players(
        self, filters: PlayerFilter = PlayerFilter(), now_ms: int | None = None,
        limit: int = 1000, offset: int = 0,
    ) -> list[Player]:
        limit = _integer(limit, minimum=1)
        offset = _integer(offset)
        if limit is None or offset is None:
            raise ValueError("Pagination must use integer values")
        where, args = self._where(filters, now_ms)
        with self._connection(readonly=True) as db:
            rows = db.execute(
                "SELECT * FROM scanner_players" + where +
                " ORDER BY name_fold,player_key LIMIT ? OFFSET ?", (*args, limit, offset),
            ).fetchall()
        return [_row_player(row) for row in rows]

    def count_players(self, filters: PlayerFilter = PlayerFilter(), now_ms: int | None = None) -> int:
        where, args = self._where(filters, now_ms)
        with self._connection(readonly=True) as db:
            return db.execute("SELECT COUNT(*) FROM scanner_players" + where, args).fetchone()[0]

    def delete_players(self, keys: Iterable[int]) -> int:
        keys = list({_integer(key, minimum=1) for key in keys})
        if any(key is None for key in keys):
            raise ValueError("Player keys must be integers")
        with self._connection(readonly=False) as db:
            # Do not use total_changes: FK alias deletions count there too.
            deleted = 0
            for key in keys:
                deleted += db.execute("DELETE FROM scanner_players WHERE player_key=?", (key,)).rowcount
            return deleted

    def clear(self) -> int:
        with self._connection(readonly=False) as db:
            return db.execute("DELETE FROM scanner_players").rowcount

    def get_setting(self, key: str, default: object = None) -> object:
        with self._connection(readonly=True) as db:
            row = db.execute("SELECT value_json FROM scanner_settings WHERE key=?", (key,)).fetchone()
            return default if row is None else json.loads(row[0])

    def set_setting(self, key: str, value: object) -> None:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        with self._connection(readonly=False) as db:
            db.execute("INSERT INTO scanner_settings VALUES (?,?) ON CONFLICT(key) "
                       "DO UPDATE SET value_json=excluded.value_json", (key, encoded))
