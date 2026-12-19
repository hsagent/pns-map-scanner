"""Explicit standalone passive schema monitor. Importing starts nothing."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import asdict
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from time import monotonic

from .connections import (
    capture_arguments, find_capture_interfaces, find_game_connection, find_game_connections,
)
from .map_session import MapSession
from .schema import ShapeLimits
from .storage import PlayerStore
from .stream import DiscoveryStream, DiscoveryStreamError, MAX_LINE_BYTES
from .verification import read_city_reference


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="PNS Map Scanner — passive schema discovery")
    mode = result.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list-connections", action="store_true")
    mode.add_argument("--list-interfaces", action="store_true")
    mode.add_argument("--listen", action="store_true")
    result.add_argument("--source", choices=("auto", "pc", "ldplayer"), default="auto")
    result.add_argument("--port", type=int, choices=(8013, 8085), default=8013)
    result.add_argument("--tshark", type=Path)
    result.add_argument("--interface")
    result.add_argument("--expected-pid", type=int)
    result.add_argument("--expected-local-ip")
    result.add_argument("--expected-local-port", type=int)
    result.add_argument("--expected-remote-ip")
    result.add_argument("--verify-reference-stdin", action="store_true",
                        help="Read one private UTF-8 city reference JSON line from stdin; output checks only")
    result.add_argument("--db", type=Path, default=None,
                        help="Optional scanner-owned SQLite DB for passive worldmap castle ingestion")
    result.add_argument("--duration", type=int, default=30,
                        help="Seconds, 1..300; 0 means continuous until Ctrl+C")
    return result


def capture_environment(config_dir: str) -> dict[str, str]:
    """Keep keys, global Wireshark profiles and plugins out of this capture."""
    excluded = {"SSLKEYLOGFILE", "WIRESHARK_APPDATA", "WIRESHARK_CONFIG_DIR",
                "WIRESHARK_PLUGIN_DIR", "WIRESHARK_PLUGIN_DIRS", "WIRESHARK_EXTCAP_DIR",
                "LUA_PATH", "LUA_CPATH", "PYTHONHOME", "PYTHONPATH"}
    environment = {key: value for key, value in os.environ.items() if key.upper() not in excluded}
    environment["WIRESHARK_CONFIG_DIR"] = config_dir
    return environment


def _create_capture_job() -> int:
    # The monitor is a separate process; never call this from the GUI process.
    if os.name != "nt":
        raise OSError("Windows capture containment required")

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimits), ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise OSError("Capture containment failed")
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
    if (not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        kernel.CloseHandle(job)
        raise OSError("Capture containment failed")
    # This sole noninherited handle is closed by the OS when the host exits.
    return int(job)


def _emit(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=True, separators=(",", ":")), flush=True)


class _CaptureOutputReader:
    """Read bounded lines off the main thread so a silent pipe cannot hang it.

    Only this reader closes stdout: closing a BufferedReader from another
    thread can itself block on its read lock. A stalled daemon reader cannot
    delay the dedicated host indefinitely; its owned capture job ends when
    that host exits. The queue retains at most eight bounded lines in RAM.
    """

    POLL_SECONDS = 0.1
    JOIN_SECONDS = 1.0

    def __init__(self, source) -> None:
        self._source = source
        self._messages: Queue[tuple[str, bytes | None]] = Queue(maxsize=8)
        self._stop = Event()
        self._thread = Thread(target=self._run, name="pns-map-capture-output", daemon=True)
        try:
            self._thread.start()
        except RuntimeError:
            raise OSError("Capture output reader failed to start") from None

    def _send(self, kind: str, line: bytes | None = None) -> None:
        while not self._stop.is_set():
            try:
                self._messages.put((kind, line), timeout=self.POLL_SECONDS)
                return
            except Full:
                continue

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                line = self._source.readline(MAX_LINE_BYTES + 2)
                if not isinstance(line, bytes):
                    self._send("error")
                    return
                if not line:
                    self._send("eof")
                    return
                if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                    self._send("error")
                    return
                self._send("line", line)
        except Exception:
            # Never let a reader traceback expose captured bytes or tool errors.
            self._send("error")
        finally:
            try:
                self._source.close()
            except Exception:
                pass

    def read(self, timeout: float) -> tuple[str, bytes | None] | None:
        try:
            return self._messages.get(timeout=timeout)
        except Empty:
            return None

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self.JOIN_SECONDS)
        while True:
            try:
                self._messages.get_nowait()
            except Empty:
                break


def main(argv: list[str] | None = None, *, _dedicated_host: bool = False) -> int:
    """List flows or listen inside a dedicated python -m host process.

    The listener assigns its own process tree to a kill-on-close Windows job.
    A library call must never assign the caller process to that job.
    """
    args = parser().parse_args(argv)
    child = None
    stream = None
    store = None
    ingest_totals = {
        "inserted": 0, "updated": 0, "unchanged": 0, "skipped": 0,
        "enter_opened": 0, "move_ingested": 0,
        "move_ignored_no_context": 0, "left_closed": 0,
    }
    result = 0
    stop_reason = "not_started"
    try:
        if args.list_connections:
            connections = find_game_connections(args.port)
            for item in connections:
                if args.source in ("auto", item.source):
                    _emit({"source": item.source, "pid": item.process_id,
                           "local_ip": item.local_ip, "local_port": item.local_port,
                           "remote_ip": item.remote_ip, "remote_port": item.remote_port})
            return 0
        if args.list_interfaces:
            for iface in find_capture_interfaces():
                _emit({"device": iface.device, "friendly_name": iface.friendly_name,
                       "ipv4_addresses": list(iface.ipv4_addresses)})
            return 0
        if not 0 <= args.duration <= 300:
            raise ValueError()
        if not _dedicated_host:
            raise ValueError()
        if (args.tshark is None or not args.tshark.is_absolute()
                or args.tshark.name.lower() != "tshark.exe" or not args.tshark.is_file()
                or args.interface is None):
            raise ValueError()
        connection = find_game_connection(args.source, args.port)
        expected = (args.expected_pid, args.expected_local_ip, args.expected_local_port, args.expected_remote_ip)
        if any(value is not None for value in expected):
            actual = (connection.process_id, connection.local_ip, connection.local_port, connection.remote_ip)
            if expected != actual:
                raise ValueError()
        command = [str(args.tshark), *capture_arguments(args.interface, connection)]
        if args.duration:
            command.extend(["-a", f"duration:{args.duration}"])
        reference = read_city_reference(sys.stdin.buffer) if args.verify_reference_stdin else None
        monitor_limits = ShapeLimits(
            max_body_bytes=512 * 1024,
            max_nodes=32768,
            max_array_items=512,
        )
        map_session = None
        if args.db is not None:
            store = PlayerStore(args.db)
            store.initialize()
            map_session = MapSession(limits=monitor_limits)
        stream = DiscoveryStream(
            connection,
            max_pending_bytes=max(256 * 1024, monitor_limits.max_body_bytes * 2),
            reference=reference,
            limits=monitor_limits,
            map_session=map_session,
        )
        reference = None
        _job = _create_capture_job()
        with tempfile.TemporaryDirectory(prefix="pns-map-schema-") as config_dir:
            child = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, close_fds=True,
                env=capture_environment(config_dir), creationflags=subprocess.CREATE_NO_WINDOW,
            )
            reader = None
            try:
                if child.stdout is None:
                    raise OSError()
                deadline = monotonic() + args.duration if args.duration else None
                reader = _CaptureOutputReader(child.stdout)
                _emit({"status": "listening", "framing": "candidate_47_byte",
                       "duration": args.duration,
                       "player_mapping": "worldmap_session" if store is not None else "unconfirmed",
                       "reference_verification": args.verify_reference_stdin})
                duration_elapsed = False
                while True:
                    remaining = deadline - monotonic() if deadline is not None else None
                    if remaining is not None and remaining <= 0:
                        duration_elapsed = True
                        break
                    message = reader.read(min(reader.POLL_SECONDS, remaining)
                                          if remaining is not None else reader.POLL_SECONDS)
                    if message is None:
                        continue
                    kind, line = message
                    if kind == "eof":
                        stop_reason = "eof"
                        break
                    if kind != "line" or line is None:
                        raise DiscoveryStreamError("Invalid capture line")
                    for event in stream.add_line_events(line):
                        route = {
                            "profile": event.route.profile, "status": event.route.status,
                            "module_id": event.route.module_id, "command_id": event.route.command_id,
                        }
                        shape = event.shape
                        _emit({"status": "schema", "paths": shape.paths,
                               "truncated": shape.truncated, "flags": shape.flags,
                               "error": shape.error, "route": route})
                        if event.verification is not None:
                            _emit({"status": "city_verification", "route": route,
                                   "verification": asdict(event.verification)})
                        if event.map_diagnostic is not None:
                            _emit({"status": "map_diagnostic", "route": route,
                                   "diagnostic": asdict(event.map_diagnostic)})
                    if store is not None:
                        for map_event in stream.map_events:
                            if map_event.action in ingest_totals:
                                ingest_totals[map_event.action] += 1
                            if map_event.players:
                                batch = store.upsert_players(map_event.players)
                                ingest_totals["inserted"] += batch.inserted
                                ingest_totals["updated"] += batch.updated
                                ingest_totals["unchanged"] += batch.unchanged
                                ingest_totals["skipped"] += batch.skipped
                            else:
                                batch = None
                            _emit({
                                "status": "map_ingest",
                                "action": map_event.action,
                                "active_context": map_event.context is not None,
                                "extracted": len(map_event.players),
                                "non_castle_entries": map_event.non_castle_entries,
                                "malformed_entries": map_event.malformed_entries,
                                "error": map_event.error,
                                "inserted": batch.inserted if batch is not None else 0,
                                "updated": batch.updated if batch is not None else 0,
                                "unchanged": batch.unchanged if batch is not None else 0,
                                "skipped": batch.skipped if batch is not None else 0,
                            })
                if not duration_elapsed:
                    remaining = deadline - monotonic() if deadline is not None else None
                    if remaining is not None and remaining <= 0:
                        duration_elapsed = True
                    else:
                        wait_timeout = min(5, remaining) if remaining is not None else 5
                        try:
                            result = 0 if child.wait(timeout=wait_timeout) == 0 else 2
                            if result:
                                stop_reason = "failed"
                        except subprocess.TimeoutExpired:
                            if remaining is None or remaining > 5:
                                raise
                            duration_elapsed = True
                if duration_elapsed:
                    stop_reason = "duration_elapsed"
                    _emit({"status": "stopped", "reason": "duration_elapsed"})
                    result = 0
            finally:
                try:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=5)
                finally:
                    if reader is not None:
                        reader.close()
                    elif child.stdout is not None:
                        child.stdout.close()
    except KeyboardInterrupt:
        stop_reason = "interrupted"
        result = 0
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        # Never display raw stderr, command line, captured bytes or exceptions.
        _emit({"status": "failed", "reason": "capture_or_candidate_framing_failed"})
        stop_reason = "failed"
        result = 2
    finally:
        if stream is not None:
            pending = stream.pending_bytes
            stream.close()
            summary = {"status": "summary", "stop_reason": stop_reason, "records": stream.records,
                       "payload_bytes": stream.payload_bytes, "frames": stream.frames,
                       "opaque_frames": stream.opaque_frames,
                       "compressed_frames": stream.compressed_frames,
                       "decompressed_frames": stream.decompressed_frames,
                       "accepted": stream.catalog.accepted, "rejected": stream.catalog.rejected,
                       "unique_shapes": len(stream.catalog.observations),
                       "evicted_shapes": stream.catalog.evicted, "pending_bytes": pending,
                       "synchronized": stream.synchronized,
                       "skipped_prefix_bytes": stream.skipped_prefix_bytes}
            if store is not None:
                summary["map_ingest"] = dict(ingest_totals)
            _emit(summary)
    return result


if __name__ == "__main__":
    raise SystemExit(main(_dedicated_host=True))
