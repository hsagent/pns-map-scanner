"""Read-only Windows TCP ownership and exact passive capture arguments.

The selection helpers are portable and perform no I/O. Windows discovery
reads established IPv4 connections and executable paths; it does not open
game connections, inject into processes, or start TShark. Executable path
classification is a selection heuristic, not proof of protocol identity.
"""

from __future__ import annotations

import ctypes
import ipaddress
import os
from pathlib import PureWindowsPath
import re
import socket
import struct
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from uuid import UUID


_GAME_PORTS = (8013, 8085)
_LDPLAYER_NAMES = frozenset({
    "ld9boxheadless.exe", "ldvboxheadless.exe", "dnplayer.exe", "ldplayer.exe",
})
_INTERFACE = re.compile(
    r"\\Device\\NPF_\{([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\}",
    re.IGNORECASE | re.ASCII,
)
_MAX_TCP_TABLE_BYTES = 16 * 1024 * 1024


def _ipv4(value: str) -> str:
    try:
        if not isinstance(value, str):
            raise ValueError
        address = ipaddress.IPv4Address(value)
        if (address.is_unspecified or address.is_loopback or address.is_multicast
                or int(address) == 0xFFFFFFFF):
            raise ValueError
    except ValueError:
        raise ValueError("A concrete non-loopback IPv4 address is required") from None
    return str(address)


def _port(value: int) -> None:
    if type(value) is not int or value not in _GAME_PORTS:
        raise ValueError("Only game ports 8013 and 8085 are supported")


@dataclass(frozen=True, slots=True)
class GameConnection:
    local_ip: str
    local_port: int
    remote_ip: str
    remote_port: int
    process_id: int
    source: str = "pc"
    process_name: str = "game.exe"

    def __post_init__(self) -> None:
        object.__setattr__(self, "local_ip", _ipv4(self.local_ip))
        object.__setattr__(self, "remote_ip", _ipv4(self.remote_ip))
        if type(self.local_port) is not int or not 1 <= self.local_port <= 65535:
            raise ValueError("Invalid client TCP port")
        _port(self.remote_port)
        if type(self.process_id) is not int or not 1 <= self.process_id <= 0xFFFFFFFF:
            raise ValueError("Invalid TCP owner process ID")
        if not isinstance(self.source, str) or self.source not in {"pc", "ldplayer"}:
            raise ValueError("Invalid game connection source")
        if not isinstance(self.process_name, str):
            raise ValueError("Invalid TCP owner process name")
        name = self.process_name.lower()
        if ((self.source == "pc" and name != "game.exe")
                or (self.source == "ldplayer" and name not in _LDPLAYER_NAMES)):
            raise ValueError("Invalid TCP owner process name")
        object.__setattr__(self, "process_name", name)

    @property
    def bpf_filter(self) -> str:
        """One IPv4 TCP direction only: selected server to selected client."""
        return (
            f"ip and tcp and src host {self.remote_ip} and src port {self.remote_port} "
            f"and dst host {self.local_ip} and dst port {self.local_port}"
        )


def normalize_capture_interface(interface: str) -> str:
    """Accept one explicit Npcap GUID; no names, indices, or all-interface mode."""
    match = _INTERFACE.fullmatch(interface) if isinstance(interface, str) else None
    if match is None or UUID(match[1]).int == 0:
        raise ValueError("One explicit Npcap interface GUID is required")
    return "\\Device\\NPF_{" + str(UUID(match[1])).upper() + "}"


def capture_arguments(interface: str, connection: GameConnection) -> list[str]:
    """Prepare stdout-only payload fields; never write PCAP or broaden the flow."""
    selected = normalize_capture_interface(interface)
    if not isinstance(connection, GameConnection):
        raise ValueError("One validated game connection is required")
    return [
        "-n", "-p", "--disable-protocol", "tls", "--disable-protocol", "quic",
        "-i", selected, "-f", connection.bpf_filter,
        "-M", "10000", "-s", "65535", "-l", "-T", "fields",
        "-E", "header=n", "-E", "separator=/t", "-E", "quote=n", "-E", "occurrence=f",
        "-e", "frame.number", "-e", "frame.time_epoch", "-e", "ip.src", "-e", "ip.dst",
        "-e", "tcp.srcport", "-e", "tcp.dstport", "-e", "tcp.seq_raw", "-e", "tcp.payload",
    ]


def classify_capture_owner(path: str) -> str | None:
    """Classify an absolute executable path by known product folder/name pairs."""
    if not isinstance(path, str) or len(path) > 32768 or any(not ch.isprintable() for ch in path):
        return None
    parsed = PureWindowsPath(path)
    if not parsed.is_absolute() or ".." in parsed.parts:
        return None
    name = parsed.name.lower()
    folders = {part.lower() for part in parsed.parts[:-1]}
    if name == "game.exe" and folders & {"puzzles & survival", "puzzles & conquest", "37games"}:
        return "pc"
    if name in _LDPLAYER_NAMES and any("ldplayer" in folder for folder in folders):
        return "ldplayer"
    return None


def select_game_connection(
    connections: Sequence[GameConnection], source: str = "auto", remote_port: int = 8013,
) -> GameConnection:
    """Select exactly one matching flow; ambiguity never expands a capture."""
    _port(remote_port)
    if not isinstance(source, str) or source not in {"auto", "pc", "ldplayer"}:
        raise ValueError("Unknown capture source")
    if (not isinstance(connections, Sequence)
            or any(not isinstance(item, GameConnection) for item in connections)):
        raise ValueError("A current sequence of game connections is required")
    selected = tuple(item for item in connections if item.remote_port == remote_port
                     and (source == "auto" or item.source == source))
    if len(selected) != 1:
        raise ValueError("Exactly one matching game connection is required; capture was not broadened")
    return selected[0]


class _TcpRow(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_uint32), ("local_address", ctypes.c_uint32),
        ("local_port", ctypes.c_uint32), ("remote_address", ctypes.c_uint32),
        ("remote_port", ctypes.c_uint32), ("pid", ctypes.c_uint32),
    ]


def _connections_from_tcp_buffer(
    table: ctypes.Array, size: int, remote_port: int, resolve_owner: Callable[[int], str | None],
) -> tuple[GameConnection, ...]:
    """Parse only bounded rows from a caller-owned Windows TCP table buffer."""
    _port(remote_port)
    if not 4 <= size <= min(ctypes.sizeof(table), _MAX_TCP_TABLE_BYTES):
        raise OSError("Invalid local TCP table size")
    count = struct.unpack_from("<I", table)[0]
    if count > (size - 4) // ctypes.sizeof(_TcpRow):
        raise OSError("Invalid local TCP table row count")
    owners: dict[int, str | None] = {}
    matches: set[GameConnection] = set()
    for index in range(count):
        row = _TcpRow.from_buffer_copy(table, 4 + index * ctypes.sizeof(_TcpRow))
        if row.state != 5 or socket.ntohs(row.remote_port & 0xFFFF) != remote_port:
            continue
        if row.pid not in owners:
            owners[row.pid] = resolve_owner(int(row.pid))
        path = owners[row.pid]
        source = classify_capture_owner(path)
        if source is None:
            continue
        try:
            matches.add(GameConnection(
                socket.inet_ntoa(struct.pack("<I", row.local_address)),
                socket.ntohs(row.local_port & 0xFFFF),
                socket.inet_ntoa(struct.pack("<I", row.remote_address)), remote_port, int(row.pid),
                source, PureWindowsPath(path).name,
            ))
        except ValueError:
            continue
    return tuple(sorted(matches, key=lambda item: (item.source, item.process_id, item.local_port)))


def find_game_connections(remote_port: int = 8013) -> tuple[GameConnection, ...]:
    """Read local TCP ownership via Windows APIs without network requests."""
    _port(remote_port)
    if os.name != "nt":
        raise OSError("TCP ownership discovery requires Windows")
    try:
        # LOAD_LIBRARY_SEARCH_SYSTEM32 avoids a DLL search next to the application.
        iphlp = ctypes.WinDLL("iphlpapi.dll", use_last_error=True, winmode=0x00000800)
        kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
    except (AttributeError, OSError):
        raise OSError("Windows TCP ownership APIs are unavailable") from None
    query = iphlp.GetExtendedTcpTable
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int32,
                      ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    query.restype = ctypes.c_uint32
    size = ctypes.c_uint32()
    status = query(None, ctypes.byref(size), False, socket.AF_INET, 5, 0)
    if status not in (0, 122):
        raise OSError("Unable to read the local TCP table")
    table = None
    for _ in range(3):
        if not 4 <= size.value <= _MAX_TCP_TABLE_BYTES:
            raise OSError("Local TCP table exceeds the size limit")
        table = ctypes.create_string_buffer(size.value)
        capacity = ctypes.sizeof(table)
        status = query(table, ctypes.byref(size), False, socket.AF_INET, 5, 0)
        if status == 122:
            if not capacity < size.value <= _MAX_TCP_TABLE_BYTES:
                raise OSError("Windows reported an invalid TCP table size")
            continue
        if status != 0:
            raise OSError("Unable to read the local TCP table")
        break
    else:
        raise OSError("Local TCP table kept changing; retry discovery")
    if table is None or not 4 <= size.value <= ctypes.sizeof(table):
        raise OSError("Invalid local TCP table size")

    kernel.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                                ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    kernel.QueryFullProcessImageNameW.restype = ctypes.c_int32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.restype = ctypes.c_int32

    def resolve_owner(pid: int) -> str | None:
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            name = ctypes.create_unicode_buffer(32768)
            length = ctypes.c_uint32(len(name))
            if not kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(length)):
                return None
            return name.value
        finally:
            kernel.CloseHandle(handle)

    return _connections_from_tcp_buffer(table, size.value, remote_port, resolve_owner)


def find_game_connection(source: str = "auto", remote_port: int = 8013) -> GameConnection:
    return select_game_connection(find_game_connections(remote_port), source, remote_port)
