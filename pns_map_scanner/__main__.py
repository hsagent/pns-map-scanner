from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path


def default_database_path() -> Path:
    """Use a writable per-user directory, never an installed bot database."""
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "PNS Map Scanner" / "players.db"
    data = os.environ.get("XDG_DATA_HOME")
    return (Path(data) if data else Path.home() / ".local" / "share") / "pns-map-scanner" / "players.db"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="PNS Map Scanner — local player database")
    result.add_argument("--db", type=Path, default=None, help="Scanner-owned destination SQLite database")
    result.add_argument("--source", type=Path, default=None, help="Legacy PlayersDB.db to select for read-only import")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        destination = (args.db or default_database_path()).expanduser().resolve()
        source = args.source.expanduser().resolve() if args.source else None
        same = source is not None and (source == destination or (source.exists() and destination.exists() and source.samefile(destination)))
    except OSError:
        print("Не удалось проверить пути к базам данных.", file=sys.stderr)
        return 2
    if same:
        print("Источник и собственная база сканера должны быть разными файлами.", file=sys.stderr)
        return 2
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        from .storage import PlayerStore
        from .window import ScannerWindow
    except ImportError:
        print("Для интерфейса нужен PySide6-Essentials; используйте окружение решателей.", file=sys.stderr)
        return 2

    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName("PNS Map Scanner")
    app.setOrganizationName("PNS Local Tools")
    try:
        store = PlayerStore(destination)
        store.initialize()
        window = ScannerWindow(store, source=source)
        window.detect_live_environment()
    except (OSError, sqlite3.Error, ValueError) as exc:
        QMessageBox.critical(None, "Не удалось открыть сканер", str(exc))
        return 2
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
