from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from pns_map_scanner.models import ImportResult, Player, PlayerFilter
from pns_map_scanner.shield import format_shield_end_local
from pns_map_scanner.storage import PlayerStore
from pns_map_scanner.window import ScannerWindow


def sample_player(**values) -> Player:
    return Player(**{
        "player_name": "Синтетический игрок", "player_id": "1",
        "city_level": 10, "server_id": 42,
        "last_seen_utc": "2026-12-12T10:00:00+00:00", "source": "test", **values,
    })


class FakeStore:
    def __init__(self, rows=()) -> None:
        self.rows = list(rows)
        self.settings = {}
        self.deleted = []
        self.clear_calls = 0
        self.import_calls = []
        self.read_calls = []
        self.filter_calls = []

    def count_players(self, filters=PlayerFilter(), now_ms=None):
        self.filter_calls.append(filters)
        return len(self.rows)

    def list_players(self, filters=PlayerFilter(), now_ms=None, limit=1000, offset=0):
        self.read_calls.append((filters, limit, offset))
        return self.rows[offset:offset + limit]

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def import_legacy(self, source):
        self.import_calls.append(Path(source))
        return ImportResult(unchanged=len(self.rows))

    def delete_players(self, keys):
        self.deleted.extend(keys)
        self.rows = [row for row in self.rows if row.player_key not in keys]
        return len(keys)

    def clear(self):
        self.clear_calls += 1
        count = len(self.rows)
        self.rows = []
        return count


class ScannerWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def make_window(self, store, source=None):
        window = ScannerWindow(store, source=source)
        self.addCleanup(self.cleanup_window, window)
        return window

    def cleanup_window(self, window):
        window.close()
        window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_default_results_limit_pages_and_clear_table_keeps_database(self):
        store = FakeStore([sample_player(player_key=index, player_id=str(index)) for index in range(1, 502)])
        window = self.make_window(store)
        self.assertEqual(window.pages.currentIndex(), 2)
        self.assertFalse(window.poll_timer.isActive())
        self.assertEqual(window.table.rowCount(), 500)
        self.assertEqual(store.read_calls[-1][1:], (500, 0))
        self.assertTrue(window.next_button.isEnabled())
        window.next_page()
        self.assertEqual(window.table.rowCount(), 1)
        self.assertEqual(store.read_calls[-1][1:], (500, 500))
        window.clear_table()
        self.assertEqual(window.table.rowCount(), 0)
        self.assertEqual(len(store.rows), 501)
        self.assertEqual(store.clear_calls, 0)
        window.load_all()
        self.assertEqual(window.table.rowCount(), 500)

    def test_numeric_sort_deletes_stable_key_only_after_confirmation(self):
        store = FakeStore([sample_player(player_key=80, city_level=30), sample_player(player_key=90, city_level=2)])
        window = self.make_window(store)
        window.table.sortItems(1, Qt.SortOrder.AscendingOrder)
        self.assertEqual(window.table.item(0, 1).text(), "2")
        self.assertEqual(window.table.item(0, 0).data(Qt.ItemDataRole.UserRole), 90)
        window.table.selectRow(0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            window.delete_selected()
        self.assertEqual(store.deleted, [])
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window.delete_selected()
        self.assertEqual(store.deleted, [90])
        self.assertEqual(window.table.rowCount(), 1)

    def test_visible_pagination_replaces_two_full_pages_and_refreshes(self):
        store = FakeStore([sample_player(player_key=index, player_id=str(index),
                                        player_name=f"Synthetic {index}", city_level=index % 37)
                           for index in range(1, 1002)])
        window = self.make_window(store)
        window.show()
        self.app.processEvents()

        def displayed_keys():
            return {window.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
                    for row in range(window.table.rowCount())}

        self.assertEqual(displayed_keys(), set(range(1, 501)))
        window.table.sortItems(1, Qt.SortOrder.AscendingOrder)
        window.next_page()
        self.app.processEvents()
        self.assertEqual(displayed_keys(), set(range(501, 1001)))
        levels = [int(window.table.item(row, 1).text()) for row in range(window.table.rowCount())]
        self.assertEqual(levels, sorted(levels))
        self.assertEqual(window.page_label.text(), "2 / 3")
        window._load_page()
        self.app.processEvents()
        self.assertEqual(displayed_keys(), set(range(501, 1001)))
        window.next_page()
        self.app.processEvents()
        self.assertEqual(displayed_keys(), {1001})
        self.assertFalse(window.next_button.isEnabled())
        window.previous_page()
        self.app.processEvents()
        self.assertEqual(displayed_keys(), set(range(501, 1001)))
        window.previous_page()
        self.app.processEvents()
        self.assertEqual(displayed_keys(), set(range(1, 501)))
        self.assertFalse(window.previous_button.isEnabled())
        self.assertTrue(window.table.updatesEnabled())
        self.assertTrue(window.table.isSortingEnabled())

    def test_filters_preserve_unicode_whitespace_and_map_unknown_fields(self):
        store = FakeStore([sample_player(player_key=1, city_level=None, x=None, y=0)])
        window = self.make_window(store)
        window.name_edit.setText("  Игрок Ω  ")
        window.alliance_edit.setText("TOP, союз")
        window.alliance_mode.setCurrentIndex(window.alliance_mode.findData("excludes"))
        window.case_sensitive.setChecked(True)
        window.region_spin.setValue(42)
        window.level_min.setValue(20)
        window.level_max.setValue(40)
        window.shield_combo.setCurrentIndex(window.shield_combo.findData("expired"))
        window.fire_combo.setCurrentIndex(window.fire_combo.findData("yes"))
        window.apply_filters()
        expected = PlayerFilter(
            name="  Игрок Ω  ", alliance="TOP, союз", alliance_mode="excludes",
            case_sensitive=True, region=42, level_min=20, level_max=40, shield="expired", fire="yes",
        )
        self.assertEqual(store.filter_calls[-1], expected)
        self.assertEqual(window.table.item(0, 4).text(), "—")
        self.assertEqual(window.table.item(0, 6).text(), "—")
        self.assertEqual(window.table.item(0, 5).text(), "—")
        window.reset_filters()
        self.assertEqual(store.filter_calls[-1], PlayerFilter())

    def test_watch_polls_selected_source_stops_on_error_and_closes_timer(self):
        store = FakeStore()
        source = Path("synthetic-players.db")
        window = self.make_window(store, source=source)
        self.assertEqual(store.import_calls, [])
        window._toggle_watch()
        self.assertTrue(window.poll_timer.isActive())
        self.assertEqual(store.import_calls, [source])
        window._poll_source()
        self.assertEqual(store.import_calls, [source, source])
        with patch.object(store, "import_legacy", side_effect=sqlite3.OperationalError("private record must not appear")):
            window._poll_source()
        self.assertFalse(window.poll_timer.isActive())
        self.assertNotIn("private record", window.watch_status.text())
        window._toggle_watch()
        self.assertTrue(window.poll_timer.isActive())
        window.close()
        self.assertFalse(window.poll_timer.isActive())

    def test_cancel_import_does_not_reimport_previous_source(self):
        store = FakeStore()
        window = self.make_window(store, source=Path("previous-source.db"))
        with patch("pns_map_scanner.window.QFileDialog.getOpenFileName", return_value=("", "")):
            window._import_dialog()
        self.assertEqual(store.import_calls, [])

    def test_clear_database_confirmation_stops_watch_but_keeps_settings(self):
        store = FakeStore([sample_player(player_key=7)])
        store.settings["scan_settings"] = {"region_columns": 12}
        window = self.make_window(store, source=Path("synthetic.db"))
        window._toggle_watch()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            window.clear_database()
        self.assertEqual(store.clear_calls, 0)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window.clear_database()
        self.assertEqual(store.clear_calls, 1)
        self.assertFalse(window.poll_timer.isActive())
        self.assertEqual(store.settings["scan_settings"], {"region_columns": 12})

    def test_settings_save_and_restore_without_starting_capture(self):
        store = FakeStore()
        window = self.make_window(store)
        window.setting_widgets["region_columns"].setValue(3)
        window.setting_widgets["region_cycles"].setValue(2)
        window.setting_widgets["region_moves"].setValue(4)
        window._save_settings()
        restored = self.make_window(store)
        self.assertEqual(restored.setting_widgets["region_columns"].value(), 3)
        self.assertIn("= 24", restored.scan_plan_label.text())
        self.assertFalse(restored.poll_timer.isActive())

    def test_real_database_filter_display_and_table_clear(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PlayerStore(Path(temporary) / "synthetic.db")
            store.initialize()
            store.upsert_players([
                sample_player(player_id="100", player_name="Тестовый Ω", union_tag="ТЕСТ", city_level=31, x=12, y=34, observed_had_fire=False),
                sample_player(player_id="101", player_name="Other", union_tag="OTHER", city_level=2),
            ])
            window = self.make_window(store)
            try:
                window.name_edit.setText("тестовый")
                window.apply_filters()
                self.assertEqual(window.table.rowCount(), 1)
                self.assertEqual(window.table.item(0, 4).text(), "12, 34")
                self.assertEqual(window.table.item(0, 6).text(), "Нет")
                window.clear_table()
                self.assertEqual(store.count_players(), 2)
            finally:
                window.close()

    def test_active_shield_shows_end_time_and_transitions_to_none_when_expired(self):
        base_ms = 1_797_271_500_000
        end_soon_ms = base_ms + 5_000
        end_later_ms = base_ms + 20_000
        store = FakeStore([
            sample_player(player_key=1, player_name="A Soon", shield_end_ms=end_soon_ms, observed_has_shield=True),
            sample_player(player_key=2, player_name="B Later", shield_end_ms=end_later_ms, observed_has_shield=True),
            sample_player(player_key=3, player_name="C Boundary", shield_end_ms=base_ms, observed_has_shield=True),
            sample_player(player_key=4, player_name="D Past", shield_end_ms=base_ms - 10_000, observed_has_shield=True),
        ])
        with patch("pns_map_scanner.window.current_time_ms", return_value=base_ms):
            window = self.make_window(store)

        def shield_by_key():
            return {
                window.table.item(row, 0).data(Qt.ItemDataRole.UserRole): window.table.item(row, 5)
                for row in range(window.table.rowCount())
            }

        self.assertTrue(window.shield_timer.isActive())
        items = shield_by_key()
        self.assertEqual(items[1].text(), format_shield_end_local(end_soon_ms))
        self.assertEqual(items[2].text(), format_shield_end_local(end_later_ms))
        self.assertEqual(items[3].text(), "Нет")
        self.assertEqual(items[4].text(), "Нет")
        self.assertIn("Щит истёк:", items[4].toolTip())

        # Sort ascending by "Щит до": "Нет" (0) comes before active future timestamps.
        window.table.sortItems(5, Qt.SortOrder.AscendingOrder)
        self.assertEqual(
            [window.table.item(row, 5).text() for row in range(4)],
            ["Нет", "Нет", format_shield_end_local(end_soon_ms), format_shield_end_local(end_later_ms)],
        )

        # Advance offline clock past first shield; cell flips to "Нет" without DB reload.
        read_count_before = len(store.read_calls)
        updated = window.refresh_expired_shields(now_ms=end_soon_ms)
        self.assertEqual(updated, 1)
        self.assertEqual(len(store.read_calls), read_count_before)
        items = shield_by_key()
        self.assertEqual(items[1].text(), "Нет")
        self.assertIn("Щит истёк:", items[1].toolTip())
        self.assertEqual(items[2].text(), format_shield_end_local(end_later_ms))
        self.assertTrue(window.shield_timer.isActive())

        # Advance offline clock past last active shield; cell flips to "Нет" and timer stops.
        updated_last = window.refresh_expired_shields(now_ms=end_later_ms)
        self.assertEqual(updated_last, 1)
        items = shield_by_key()
        self.assertEqual(items[2].text(), "Нет")
        self.assertFalse(window.shield_timer.isActive())

    def test_shield_timer_stops_on_clear_table_and_close(self):
        base_ms = 1_797_271_500_000
        store = FakeStore([
            sample_player(player_key=1, shield_end_ms=base_ms + 60_000, observed_has_shield=True),
        ])
        with patch("pns_map_scanner.window.current_time_ms", return_value=base_ms):
            window = self.make_window(store)
            self.assertTrue(window.shield_timer.isActive())
            window.clear_table()
            self.assertFalse(window.shield_timer.isActive())
            window.load_all()
            self.assertTrue(window.shield_timer.isActive())
            window.close()
            self.assertFalse(window.shield_timer.isActive())

    def test_live_monitor_arguments_validation_and_ingest_reloads_table(self):
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "scanner.db"
            fake_tshark = Path(temporary) / "tshark.exe"
            fake_tshark.write_bytes(b"")
            store = PlayerStore(db_path)
            store.initialize()
            window = self.make_window(store)
            try:
                with self.assertRaises(ValueError):
                    window.build_live_monitor_arguments()
                window.live_tshark_edit.setText(str(fake_tshark))
                window.live_interface_edit.setText(r"\Device\NPF_{01234567-89ab-cdef-0123-456789abcdef}")
                args = window.build_live_monitor_arguments()
                self.assertIn("pns_map_scanner.monitor", args)
                self.assertIn("--listen", args)
                self.assertIn(str(db_path.resolve()), args)

                window.handle_live_monitor_line('{"status":"listening","player_mapping":"worldmap_session"}')
                self.assertIn("19/4", window.live_monitor_status.text())

                store.upsert_players([sample_player(player_id="555", player_name="LiveCastle", server_id=99)])
                window.handle_live_monitor_line(
                    '{"status":"map_ingest","action":"enter_opened","active_context":true,"inserted":1,"updated":0,"unchanged":0,"skipped":0}'
                )
                self.assertEqual(window.table.rowCount(), 1)
                self.assertEqual(window.table.item(0, 0).text(), "LiveCastle")
                self.assertEqual(window.table.item(0, 3).text(), "99")

                window.handle_live_monitor_line(
                    '{"status":"map_ingest","action":"left_closed","active_context":false,"inserted":0,"updated":0,"unchanged":0,"skipped":0}'
                )
                self.assertIn("19/6", window.live_monitor_status.text())
            finally:
                window.close()

    def test_detect_live_environment_autofills_tshark_interface_and_port(self):
        from pns_map_scanner.connections import CaptureInterface, GameConnection

        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "scanner.db"
            fake_tshark = Path(temporary) / "tshark.exe"
            fake_tshark.write_bytes(b"")
            store = PlayerStore(db_path)
            store.initialize()
            window = self.make_window(store)
            iface_eth = CaptureInterface(
                r"\Device\NPF_{01234567-89AB-CDEF-0123-456789ABCDEF}",
                "Ethernet",
                ("192.0.2.10",),
            )
            iface_vpn = CaptureInterface(
                r"\Device\NPF_{11111111-2222-3333-4444-555555555555}",
                "VPN",
                ("198.51.100.5",),
            )
            conn_8085 = GameConnection(
                "192.0.2.10", 54321, "198.51.100.20", 8085, 7777, "ldplayer", "dnplayer.exe",
            )
            with (
                patch("pns_map_scanner.window.find_tshark_candidates", return_value=(fake_tshark,)),
                patch("pns_map_scanner.window.find_capture_interfaces", return_value=(iface_eth, iface_vpn)),
                patch(
                    "pns_map_scanner.window.find_game_connections",
                    side_effect=lambda port: (conn_8085,) if port == 8085 else (),
                ),
            ):
                detected = window.detect_live_environment()
            self.assertTrue(detected)
            self.assertEqual(window.live_tshark_edit.text(), str(fake_tshark))
            self.assertEqual(window.live_port_combo.currentData(), 8085)
            self.assertEqual(window.live_interface_edit.text(), iface_eth.device)
            self.assertIn("LDPlayer", window.live_connection_status.text())
            self.assertIn("Ethernet", window.live_connection_status.text())

            # Selecting another adapter in combo updates interface edit immediately.
            vpn_idx = window.live_interface_combo.findData(iface_vpn.device)
            window.live_interface_combo.setCurrentIndex(vpn_idx)
            self.assertEqual(window.live_interface_edit.text(), iface_vpn.device)

    def test_console_python_executable_prefers_python_exe_over_pythonw(self):
        from pns_map_scanner.window import _console_python_executable

        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory)
            python_exe = scripts / "python.exe"
            pythonw_exe = scripts / "pythonw.exe"
            pythonw_exe.write_bytes(b"")
            self.assertEqual(_console_python_executable(str(pythonw_exe)), str(pythonw_exe))
            python_exe.write_bytes(b"")
            self.assertEqual(_console_python_executable(str(pythonw_exe)), str(python_exe))
            self.assertEqual(_console_python_executable(str(python_exe)), str(python_exe))

    def test_filters_apply_immediately_and_observation_column_is_hidden_by_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            store = PlayerStore(Path(temporary) / "instant.db")
            store.initialize()
            store.upsert_players([
                sample_player(player_id="10", player_name="Alpha", union_tag="AAA", city_level=30, server_id=1037),
                sample_player(player_id="20", player_name="Bravo", union_tag="BBB", city_level=22, server_id=1037),
                sample_player(player_id="30", player_name="Charlie", union_tag="AAA", city_level=15, server_id=1038),
            ])
            window = self.make_window(store)
            self.assertTrue(window.table.isColumnHidden(7))
            self.assertTrue(window.table.isColumnHidden(8))
            window.show_seen.setChecked(True)
            self.assertFalse(window.table.isColumnHidden(7))
            window.show_seen.setChecked(False)
            self.assertTrue(window.table.isColumnHidden(7))

            self.assertEqual(window.table.rowCount(), 3)
            # Changing alliance, level, or name filters updates the table immediately without clicking a button.
            window.alliance_edit.setText("AAA")
            self.assertEqual(window.table.rowCount(), 2)
            window.level_min.setValue(25)
            self.assertEqual(window.table.rowCount(), 1)
            self.assertEqual(window.table.item(0, 0).text(), "Alpha")
            window.name_edit.setText("NoMatch")
            self.assertEqual(window.table.rowCount(), 0)

            # Resetting filters restores all rows cleanly in one reload and clears widgets.
            with patch.object(store, "count_players", wraps=store.count_players) as count_spy:
                window.reset_filters()
                self.assertEqual(count_spy.call_count, 1)
            self.assertEqual(window.table.rowCount(), 3)
            self.assertEqual(window.name_edit.text(), "")
            self.assertEqual(window.alliance_edit.text(), "")
            self.assertEqual(window.level_min.value(), 0)

    def test_active_database_is_preselected_immediately_and_switchable(self):
        with tempfile.TemporaryDirectory() as temporary:
            first_db = Path(temporary) / "players.db"
            second_db = Path(temporary) / "second.db"
            store = PlayerStore(first_db)
            store.initialize()
            store.upsert_players([sample_player(player_id="1", player_name="FirstDBPlayer")])

            window = self.make_window(store)
            self.assertEqual(window.active_db_edit.text(), str(first_db.resolve()))
            self.assertEqual(window.db_path_edit.text(), str(first_db.resolve()))
            self.assertEqual(window.active_db_label.text(), "База: players.db")
            self.assertFalse(window.show_legacy_source.isChecked())
            self.assertEqual(window.table.rowCount(), 1)

            # Selecting the already-open active DB in import dialog reloads gracefully without error.
            with patch("pns_map_scanner.window.QFileDialog.getOpenFileName", return_value=(str(first_db), "")):
                window._import_dialog()
            self.assertIn("уже выбрана как рабочая", window.results_status.text())

            # Switching active database creates/opens the new scanner DB immediately.
            self.assertTrue(window.switch_database(second_db))
            self.assertTrue(second_db.exists())
            self.assertEqual(window.active_db_edit.text(), str(second_db.resolve()))
            self.assertEqual(window.active_db_label.text(), "База: second.db")
            self.assertEqual(window.table.rowCount(), 0)

    def test_frozen_mode_builds_self_monitor_arguments(self):
        import sys

        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "scanner.db"
            fake_tshark = Path(temporary) / "tshark.exe"
            fake_tshark.write_bytes(b"")
            store = PlayerStore(db_path)
            store.initialize()
            window = self.make_window(store)
            window.live_tshark_edit.setText(str(fake_tshark))
            window.live_interface_edit.setText(r"\Device\NPF_{01234567-89ab-cdef-0123-456789abcdef}")
            with patch.object(sys, "frozen", True, create=True):
                args = window.build_live_monitor_arguments()
            self.assertEqual(args[0], "--monitor")
            self.assertIn("--listen", args)
            self.assertNotIn("-m", args)
            self.assertIn(str(db_path.resolve()), args)

    def test_live_capture_stays_active_and_reconnects_until_button_stopped(self):
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "scanner.db"
            fake_tshark = Path(temporary) / "tshark.exe"
            fake_tshark.write_bytes(b"")
            store = PlayerStore(db_path)
            store.initialize()
            window = self.make_window(store)
            window.live_tshark_edit.setText(str(fake_tshark))
            window.live_interface_edit.setText(r"\Device\NPF_{01234567-89ab-cdef-0123-456789abcdef}")

            spawned: list[list[str]] = []
            with patch.object(window, "_spawn_live_monitor", side_effect=spawned.append):
                window._toggle_live_monitor()
                self.assertEqual(len(spawned), 1)
                self.assertTrue(window._live_capture_active)
                self.assertEqual(window.live_monitor_button.text(), "Остановить захват")

                # Simulate monitor process exiting due to game reconnect / stream error.
                window._on_live_monitor_finished(2, None)
                self.assertTrue(window._live_capture_active)
                self.assertEqual(window.live_monitor_button.text(), "Остановить захват")
                self.assertTrue(window.live_reconnect_timer.isActive())
                self.assertIn("переподключение", window.live_monitor_status.text().lower())

                # Trigger reconnect timer callback: monitor restarts automatically.
                window.live_reconnect_timer.stop()
                with patch.object(window, "detect_live_environment", return_value=True):
                    window._restart_live_monitor_if_active()
                self.assertEqual(len(spawned), 2)
                self.assertTrue(window._live_capture_active)

                # Simulate unexpected EOF exit (code 0) while active -> still reconnects.
                window._on_live_monitor_finished(0, None)
                self.assertTrue(window._live_capture_active)
                self.assertTrue(window.live_reconnect_timer.isActive())

                # Explicit button click stops capture and cancels reconnect timer.
                window._toggle_live_monitor()
                self.assertFalse(window._live_capture_active)
                self.assertFalse(window.live_reconnect_timer.isActive())
                self.assertEqual(window.live_monitor_button.text(), "Начать захват карты")
                self.assertEqual(window.live_monitor_status.text(), "Захват трафика остановлен.")

                # After stopping, timer callback does nothing.
                window._restart_live_monitor_if_active()
                self.assertEqual(len(spawned), 2)


if __name__ == "__main__":
    unittest.main()
