"""PyInstaller entry script for PNS Map Scanner standalone Windows executable."""

from pns_map_scanner.__main__ import main


if __name__ == "__main__":
    raise SystemExit(main(_dedicated_host=True))
