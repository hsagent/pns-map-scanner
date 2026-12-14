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
from pathlib import Path, PureWindowsPath
import re
import shutil
import socket
import struct
from collections.abc import Callable, Iterable, Mapping, Sequence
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


@dataclass(frozen=True, slots=True)
class CaptureInterface:
    """One operational IPv4 network adapter mapped to its Npcap device GUID."""

    device: str
    friendly_name: str
    ipv4_addresses: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "device", normalize_capture_interface(self.device))
        if not isinstance(self.friendly_name, str):
            raise ValueError("Invalid adapter friendly name")
        object.__setattr__(self, "friendly_name", self.friendly_name.strip())
        if not isinstance(self.ipv4_addresses, Sequence) or isinstance(self.ipv4_addresses, (str, bytes)):
            raise ValueError("Adapter IPv4 addresses must be a sequence")
        seen: list[str] = []
        for raw in self.ipv4_addresses:
            addr = _ipv4(raw)
            if addr not in seen:
                seen.append(addr)
        if not seen:
            raise ValueError("At least one non-loopback IPv4 address is required")
        object.__setattr__(self, "ipv4_addresses", tuple(seen))

    @property
    def label(self) -> str:
        name = self.friendly_name or "Адаптер"
        ips = ", ".join(self.ipv4_addresses)
        return f"{name} ({ips})"


def _interfaces_from_adapter_records(
    records: Iterable[tuple[str, str, int, Sequence[str]]],
) -> tuple[CaptureInterface, ...]:
    """Normalize raw (adapter_guid, friendly_name, oper_status, ipv4s) tuples."""
    by_device: dict[str, CaptureInterface] = {}
    for guid_text, friendly_name, oper_status, raw_ips in records:
        if oper_status != 1 or not isinstance(guid_text, str):
            continue
        candidate_device = (
            guid_text if guid_text.upper().startswith("\\DEVICE\\NPF_")
            else f"\\Device\\NPF_{guid_text.strip()}"
        )
        valid_ips: list[str] = []
        for item in raw_ips:
            try:
                addr = _ipv4(item)
            except ValueError:
                continue
            if addr not in valid_ips:
                valid_ips.append(addr)
        if not valid_ips:
            continue
        try:
            iface = CaptureInterface(candidate_device, friendly_name or "", tuple(valid_ips))
        except ValueError:
            continue
        by_device[iface.device] = iface
    return tuple(sorted(by_device.values(), key=lambda item: (item.friendly_name.casefold(), item.device)))


def match_interface_for_ip(
    interfaces: Sequence[CaptureInterface], local_ip: str,
) -> CaptureInterface | None:
    """Return the unique CaptureInterface owning local_ip, or None if 0 / ambiguous."""
    target_ip = _ipv4(local_ip)
    matches = [
        iface for iface in interfaces
        if isinstance(iface, CaptureInterface) and target_ip in iface.ipv4_addresses
    ]
    return matches[0] if len(matches) == 1 else None


class _SockAddr(ctypes.Structure):
    _fields_ = [("sa_family", ctypes.c_ushort), ("sa_data", ctypes.c_char * 14)]


class _SocketAddress(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.POINTER(_SockAddr)), ("iSockaddrLength", ctypes.c_int)]


class _AdapterUnicastAddress(ctypes.Structure):
    pass


_AdapterUnicastAddress._fields_ = [
    ("Length", ctypes.c_ulong),
    ("Flags", ctypes.c_uint32),
    ("Next", ctypes.POINTER(_AdapterUnicastAddress)),
    ("Address", _SocketAddress),
]


class _AdapterAddresses(ctypes.Structure):
    pass


_AdapterAddresses._fields_ = [
    ("Length", ctypes.c_ulong),
    ("IfIndex", ctypes.c_uint32),
    ("Next", ctypes.POINTER(_AdapterAddresses)),
    ("AdapterName", ctypes.c_char_p),
    ("FirstUnicastAddress", ctypes.POINTER(_AdapterUnicastAddress)),
    ("FirstAnycastAddress", ctypes.c_void_p),
    ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.c_void_p),
    ("DnsSuffix", ctypes.c_wchar_p),
    ("Description", ctypes.c_wchar_p),
    ("FriendlyName", ctypes.c_wchar_p),
    ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", ctypes.c_uint32),
    ("Flags", ctypes.c_uint32),
    ("Mtu", ctypes.c_uint32),
    ("IfType", ctypes.c_uint32),
    ("OperStatus", ctypes.c_int),
]


def find_capture_interfaces() -> tuple[CaptureInterface, ...]:
    """Discover operational IPv4 adapters and their Npcap GUIDs via Win32 APIs."""
    if os.name != "nt":
        raise OSError("Capture interface discovery requires Windows")
    try:
        iphlp = ctypes.WinDLL("iphlpapi.dll", use_last_error=True, winmode=0x00000800)
    except (AttributeError, OSError):
        raise OSError("Windows adapter discovery APIs are unavailable") from None
    query = iphlp.GetAdaptersAddresses
    query.argtypes = [
        ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
    ]
    query.restype = ctypes.c_ulong
    flags = 0x000E  # SKIP_ANYCAST | SKIP_MULTICAST | SKIP_DNS_SERVER
    size = ctypes.c_ulong(65536)
    buffer = None
    for _ in range(3):
        if not 4 <= size.value <= _MAX_TCP_TABLE_BYTES:
            raise OSError("Adapter address buffer exceeds size limit")
        buffer = ctypes.create_string_buffer(size.value)
        status = query(socket.AF_INET, flags, None, buffer, ctypes.byref(size))
        if status == 111:  # ERROR_BUFFER_OVERFLOW
            continue
        if status == 232:  # ERROR_NO_DATA
            return ()
        if status != 0:
            raise OSError("Unable to read Windows network adapters")
        break
    else:
        raise OSError("Adapter table kept resizing; retry discovery")
    if buffer is None:
        return ()

    records: list[tuple[str, str, int, list[str]]] = []
    node = ctypes.cast(buffer, ctypes.POINTER(_AdapterAddresses))
    visited = 0
    while node and visited < 512:
        visited += 1
        current = node.contents
        raw_guid = current.AdapterName.decode("ascii", errors="ignore") if current.AdapterName else ""
        friendly = current.FriendlyName or ""
        ips: list[str] = []
        uni = current.FirstUnicastAddress
        uni_visited = 0
        while uni and uni_visited < 128:
            uni_visited += 1
            addr_entry = uni.contents
            if addr_entry.Address.lpSockaddr and addr_entry.Address.iSockaddrLength >= 8:
                sockaddr = addr_entry.Address.lpSockaddr.contents
                if sockaddr.sa_family == socket.AF_INET:
                    raw_ip = ctypes.string_at(ctypes.addressof(sockaddr) + 4, 4)
                    ips.append(socket.inet_ntoa(raw_ip))
            uni = addr_entry.Next
        records.append((raw_guid, friendly, int(current.OperStatus), ips))
        node = current.Next
    return _interfaces_from_adapter_records(records)


def _local_drive_roots() -> tuple[Path, ...]:
    if os.name != "nt":
        return ()
    try:
        kernel = ctypes.WinDLL("kernel32.dll", use_last_error=True, winmode=0x00000800)
        mask = int(kernel.GetLogicalDrives())
        get_type = kernel.GetDriveTypeW
        get_type.argtypes = [ctypes.c_wchar_p]
        get_type.restype = ctypes.c_uint
    except (AttributeError, OSError):
        return ()
    roots: list[Path] = []
    for idx in range(26):
        if not (mask & (1 << idx)):
            continue
        root_str = f"{chr(ord('A') + idx)}:\\"
        # Only DRIVE_REMOVABLE (2) and DRIVE_FIXED (3); never probe network/CD drives.
        if get_type(root_str) in (2, 3):
            roots.append(Path(root_str))
    return tuple(roots)


def find_tshark_candidates(
    *,
    search_roots: Sequence[Path] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[Path, ...]:
    """Locate existing tshark.exe files locally without executing any binary."""
    environment = os.environ if env is None else env
    candidates: list[Path] = []

    which_hit = shutil.which("tshark.exe", path=environment.get("PATH"))
    if which_hit:
        candidates.append(Path(which_hit))

    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = environment.get(var)
        if not base:
            continue
        base_path = Path(base)
        candidates.append(base_path / "Wireshark" / "tshark.exe")
        candidates.append(base_path / "Programs" / "Wireshark" / "tshark.exe")

    roots = _local_drive_roots() if search_roots is None else tuple(search_roots)
    for root in roots:
        try:
            if not root.is_dir():
                continue
            candidates.append(root / "Wireshark" / "tshark.exe")
            for folder in sorted(root.glob("WiresharkPortable*")):
                if not folder.is_dir():
                    continue
                candidates.append(folder / "App" / "Wireshark" / "tshark.exe")
                for sub in sorted(folder.glob("WiresharkPortable*")):
                    if sub.is_dir():
                        candidates.append(sub / "App" / "Wireshark" / "tshark.exe")
        except OSError:
            continue

    unique: list[Path] = []
    seen_norm: set[str] = set()
    for candidate in candidates:
        try:
            if candidate.name.lower() != "tshark.exe" or not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if not resolved.is_absolute() or resolved.name.lower() != "tshark.exe":
                continue
        except OSError:
            continue
        key = os.path.normcase(str(resolved))
        if key not in seen_norm:
            seen_norm.add(key)
            unique.append(resolved)
    return tuple(unique)
