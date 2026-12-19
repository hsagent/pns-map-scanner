# PNS Map Scanner

Standalone local player database and passive world-map traffic scanner (`PySide6` + `SQLite` + `TShark`/`Npcap`) for observing map castles without modifying game files, injecting into processes, or sending synthetic network packets.

Подробная документация на русском языке: **[README_RU.md](README_RU.md)** · Протокол и верификация: **[PROTOCOL.md](PROTOCOL.md)** · План и этапы: **[PLAN.md](PLAN.md)**.

## Features

- **Passive World-Map Session Ingestion (`19/4 → 19/5 → 19/6`):**
  - Reassembles TCP payloads in memory (`candidate_47_byte` framing with RFC 1950 `zlib` decompression when `header[42] & 1 == 1`).
  - Tracks authoritative map context from `WORLDMAP_ENTER` (`19/4`, `result == 0`, `mapType == 0`, `root.sid`), ingests castle DTOs (`elemType == 2`, `outer.elemId -> player_id`, `content.codeName -> union_tag`) from `19/4` and `19/5`, and resets context fail-closed on `19/6` or stream close/error.
  - Never writes raw packets, PCAP files, or raw JSON payloads to disk.
- **Auto-Detection (`Windows`):**
  - Automatically locates installed or portable `tshark.exe`, enumerates operational IPv4 Npcap adapters (`\Device\NPF_{GUID}` via Win32 `GetAdaptersAddresses`), and matches active game TCP connections (`8013` / `8085`).
- **Local SQLite Database & Instant UI Filtering:**
  - Automatically creates and selects `players.db` in the scanner directory on startup (switchable in UI or via `--db`).
  - Instant search/filtering by player name (full Unicode), alliance tag (`contains` / `equals` / `excludes`, comma-separated), region, castle level range, shield state, and fire state.
  - Offline shield expiration countdown (`shieldEnd` in Unix ms): displays local expiration time (`DD.MM.YYYY HH:MM:SS`) while active and automatically transitions cells to `Нет` once expired.
  - Optional read-only (`mode=ro`, `query_only=ON`) import from legacy `PlayersDB.db` or another scanner `players.db`.

## Requirements

- Windows 10/11 x64
- Python `>= 3.12`
- `PySide6-Essentials == 6.12.0`
- Wireshark / TShark + Npcap (for live passive map capture)

## Quick Start

### Option 1 — Prebuilt Windows Executable (Recommended)

1. Download `PNSMapScanner.exe` from the [latest GitHub Release](https://github.com/hsagent/pns-map-scanner/releases/latest).
2. Place `PNSMapScanner.exe` in any writable folder and double-click it — `players.db` is created and selected automatically right next to the `.exe`.
3. For live passive map capture, make sure Wireshark/TShark + Npcap are installed (auto-detected on startup).

### Option 2 — Run or Build from Source

1. Create a virtual environment in the project folder and install dependencies:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e .
   ```

2. Launch the GUI in one click (starts detached via `pythonw.exe`):

   ```cmd
   run-map-scanner.cmd
   ```

3. Build the standalone `dist\PNSMapScanner.exe` locally (requires `pyinstaller` in `.venv`):

   ```cmd
   scripts\build-exe.cmd
   ```

## CLI Diagnostics & Tests

List active game connections or Npcap capture interfaces:

```powershell
.\.venv\Scripts\python.exe -m pns_map_scanner.monitor --list-connections
.\.venv\Scripts\python.exe -m pns_map_scanner.monitor --list-interfaces
```

Run the full offline synthetic test suite (`368` tests, offscreen Qt, temporary databases only):

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m unittest discover -s tests -v
```
