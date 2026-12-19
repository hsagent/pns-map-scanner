from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path


def application_directory() -> Path:
    """Return the launcher / installation directory (or CWD when installed into site-packages)."""
    env_home = os.environ.get("SCANNER_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    package_parent = Path(__file__).resolve().parent.parent
    if package_parent.name.lower() in ("site-packages", "dist-packages"):
        return Path.cwd().resolve()
    return package_parent


def default_database_path() -> Path:
    """Create and use players.db in the launcher / installation directory by default."""
    return application_directory() / "players.db"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="PNS Map Scanner — local player database")
    result.add_argument("--db", type=Path, default=None, help="Scanner-owned destination SQLite database")
    result.add_argument("--source", type=Path, default=None, help="Legacy PlayersDB.db to select for read-only import")
    return result


def main(argv: list[str] | None = None, *, _dedicated_host: bool = False) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "--monitor":
        if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
            try:
                sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass
        from .monitor import main as monitor_main

        return monitor_main(raw_argv[1:], _dedicated_host=_dedicated_host)

    args = parser().parse_args(raw_argv)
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
    raise SystemExit(main(_dedicated_host=True))
