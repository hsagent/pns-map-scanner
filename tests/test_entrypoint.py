import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pns_map_scanner.__main__ import default_database_path, main, parser


class EntrypointTests(unittest.TestCase):
    def test_default_database_uses_per_user_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"LOCALAPPDATA": directory}):
                self.assertEqual(default_database_path(), Path(directory) / "PNS Map Scanner" / "players.db")
            self.assertEqual(list(Path(directory).iterdir()), [])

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
