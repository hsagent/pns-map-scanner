import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pns_map_scanner.__main__ as entrypoint
from pns_map_scanner.__main__ import default_database_path, main, parser


class EntrypointTests(unittest.TestCase):
    def test_default_database_uses_launcher_or_install_directory_without_touching_disk(self):
        expected_root = Path(entrypoint.__file__).resolve().parent.parent
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SCANNER_HOME", None)
            self.assertEqual(default_database_path(), expected_root / "players.db")

        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"SCANNER_HOME": directory}):
                self.assertEqual(default_database_path(), Path(directory).resolve() / "players.db")
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_default_database_supports_frozen_exe_and_site_packages_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            install_dir = Path(directory) / "app"
            install_dir.mkdir()
            fake_exe = install_dir / "PNSMapScanner.exe"
            with (
                patch.dict(os.environ, {}, clear=False),
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "executable", str(fake_exe)),
            ):
                os.environ.pop("SCANNER_HOME", None)
                self.assertEqual(default_database_path(), install_dir.resolve() / "players.db")

            site_pkg_main = Path(directory) / "Lib" / "site-packages" / "pns_map_scanner" / "__main__.py"
            run_dir = Path(directory) / "run-here"
            run_dir.mkdir()
            with (
                patch.dict(os.environ, {}, clear=False),
                patch.object(entrypoint, "__file__", str(site_pkg_main)),
                patch("pathlib.Path.cwd", return_value=run_dir),
            ):
                os.environ.pop("SCANNER_HOME", None)
                self.assertEqual(default_database_path(), run_dir.resolve() / "players.db")

    def test_parser_does_not_open_or_create_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "missing.db"
            args = parser().parse_args(["--db", str(path)])
            self.assertEqual(args.db, path)
            self.assertFalse(path.exists())

    def test_same_source_and_destination_rejected_before_gui_or_database_write(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "original.db"
            path.write_bytes(b"untouched")
            with patch("sys.stderr"):
                self.assertEqual(main(["--db", str(path), "--source", str(path)]), 2)
            self.assertEqual(path.read_bytes(), b"untouched")

    def test_monitor_submode_dispatches_directly_to_monitor_main(self):
        with patch("pns_map_scanner.monitor.main", return_value=0) as monitor_main:
            self.assertEqual(main(["--monitor", "--list-interfaces"]), 0)
            monitor_main.assert_called_once_with(["--list-interfaces"], _dedicated_host=False)
        with patch("pns_map_scanner.monitor.main", return_value=0) as monitor_main:
            self.assertEqual(main(["--monitor", "--listen"], _dedicated_host=True), 0)
            monitor_main.assert_called_once_with(["--listen"], _dedicated_host=True)
