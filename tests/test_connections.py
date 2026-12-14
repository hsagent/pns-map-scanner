from __future__ import annotations

import ctypes
from dataclasses import replace
from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from pns_map_scanner import connections
from pns_map_scanner.connections import (
    CaptureInterface, GameConnection, capture_arguments, classify_capture_owner,
    find_game_connection, find_game_connections, find_tshark_candidates,
    match_interface_for_ip, normalize_capture_interface, select_game_connection,
)


_INTERFACE = r"\Device\NPF_{00112233-4455-6677-8899-aabbccddeeff}"
_PC_PATH = r"Q:\Synthetic\Puzzles & Survival\game.exe"
_LD_PATH = r"Q:\Synthetic\LDPlayer9\ld9boxheadless.exe"


def _connection(**changes) -> GameConnection:
    values = dict(local_ip="192.0.2.10", local_port=45678, remote_ip="198.51.100.20",
                  remote_port=8013, process_id=123, source="pc", process_name="game.exe")
    values.update(changes)
    return GameConnection(**values)


def _tcp_buffer(rows: list[tuple[int, str, int, str, int, int]]) -> ctypes.Array:
    data = bytearray(struct.pack("<I", len(rows)))
    for state, local_ip, local_port, remote_ip, remote_port, pid in rows:
        data.extend(struct.pack(
            "<6I", state, struct.unpack("<I", socket.inet_aton(local_ip))[0],
            socket.htons(local_port), struct.unpack("<I", socket.inet_aton(remote_ip))[0],
            socket.htons(remote_port), pid,
        ))
    return ctypes.create_string_buffer(bytes(data), len(data))


class GameConnectionTests(unittest.TestCase):
    def test_exact_server_to_client_bpf_contains_no_reverse_flow(self):
        connection = _connection()
        self.assertEqual(connection.bpf_filter,
                         "ip and tcp and src host 198.51.100.20 and src port 8013 "
                         "and dst host 192.0.2.10 and dst port 45678")
        self.assertNotIn(" or ", connection.bpf_filter)

    def test_invalid_addresses_ports_processes_and_names_are_rejected(self):
        cases = (
            {"local_ip": "127.0.0.1"}, {"remote_ip": "0.0.0.0"},
            {"remote_ip": "224.0.0.1"}, {"remote_ip": "255.255.255.255"},
            {"local_ip": "::1"}, {"remote_ip": "198.51.100.20 or tcp"},
            {"local_ip": 123}, {"local_port": 0}, {"local_port": 65536},
            {"local_port": True}, {"remote_port": 443}, {"remote_port": True},
            {"process_id": 0}, {"process_id": 1 << 32}, {"process_id": True},
            {"source": "auto"}, {"process_name": "other.exe"},
            {"process_name": "game.exe\n"}, {"source": "ldplayer"},
        )
        for changes in cases:
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    _connection(**changes)
        self.assertEqual(_connection(process_name="GAME.EXE").process_name, "game.exe")
        self.assertEqual(_connection(remote_port=8085).remote_port, 8085)

    def test_capture_arguments_are_stdout_only_exact_and_bounded(self):
        arguments = capture_arguments(_INTERFACE, _connection())
        self.assertEqual(arguments[arguments.index("-i") + 1],
                         r"\Device\NPF_{00112233-4455-6677-8899-AABBCCDDEEFF}")
        self.assertEqual(arguments[arguments.index("-f") + 1], _connection().bpf_filter)
        self.assertEqual(arguments[arguments.index("-T") + 1], "fields")
        self.assertEqual(arguments[arguments.index("-s") + 1], "65535")
        self.assertIn("-p", arguments)
        self.assertNotIn("-w", arguments)
        self.assertNotIn("-r", arguments)
        self.assertEqual([arguments[index + 1] for index, item in enumerate(arguments) if item == "-e"],
                         ["frame.number", "frame.time_epoch", "ip.src", "ip.dst",
                          "tcp.srcport", "tcp.dstport", "tcp.seq_raw", "tcp.payload"])
        with self.assertRaises(ValueError):
            capture_arguments(_INTERFACE, None)

    def test_only_one_explicit_nonzero_guid_interface_is_accepted(self):
        for value in ("any", "1", "Ethernet", "", None, _INTERFACE + " -w secret",
                      r"\Device\NPF_{00000000-0000-0000-0000-000000000000}"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "explicit Npcap"):
                    normalize_capture_interface(value)
        self.assertEqual(normalize_capture_interface(_INTERFACE.lower()),
                         r"\Device\NPF_{00112233-4455-6677-8899-AABBCCDDEEFF}")

    def test_product_classification_uses_absolute_paths_and_product_folders(self):
        for path in (_PC_PATH, r"R:\37games\game.exe", r"R:\Puzzles & Conquest\GAME.EXE"):
            self.assertEqual(classify_capture_owner(path), "pc")
        for name in ("ld9boxheadless.exe", "ldvboxheadless.exe", "dnplayer.exe", "ldplayer.exe"):
            self.assertEqual(classify_capture_owner(r"R:\Synthetic\LDPlayer9" + "\\" + name), "ldplayer")
        for path in ("game.exe", r"Puzzles & Survival\game.exe", r"R:\Other\game.exe",
                     r"R:\LDPlayer9\other.exe", r"R:\LDPlayer9\..\game.exe",
                     _PC_PATH + "\n", None):
            self.assertIsNone(classify_capture_owner(path))

    def test_auto_selection_requires_exactly_one_matching_flow(self):
        pc = _connection()
        ld = _connection(source="ldplayer", process_name="dnplayer.exe", process_id=456)
        other_port = replace(pc, remote_port=8085)
        self.assertEqual(select_game_connection((pc, other_port)), pc)
        self.assertEqual(select_game_connection((pc, ld), "pc"), pc)
        self.assertEqual(select_game_connection((pc, ld), "ldplayer"), ld)
        self.assertEqual(select_game_connection((pc, other_port), remote_port=8085), other_port)
        for values, source in (((), "auto"), ((pc, ld), "auto"), ((pc, pc), "pc"), ((ld,), "pc")):
            with self.subTest(source=source, count=len(values)):
                with self.assertRaisesRegex(ValueError, "capture was not broadened"):
                    select_game_connection(values, source)
        for values, source, port in (([None], "auto", 8013), ((pc,), "other", 8013),
                                     ((pc,), "auto", 443)):
            with self.assertRaises(ValueError):
                select_game_connection(values, source, port)

    def test_find_single_connection_preserves_requested_source_and_port(self):
        item = _connection(remote_port=8085)
        with patch.object(connections, "find_game_connections", return_value=(item,)) as finder:
            self.assertEqual(find_game_connection("pc", 8085), item)
        finder.assert_called_once_with(8085)


class TcpOwnershipBufferTests(unittest.TestCase):
    def test_windows_tcp_rows_filter_state_port_owner_and_deduplicate(self):
        table = _tcp_buffer([
            (5, "192.0.2.10", 45678, "198.51.100.20", 8013, 123),
            (5, "192.0.2.10", 45678, "198.51.100.20", 8013, 123),
            (5, "192.0.2.10", 45679, "198.51.100.20", 8013, 456),
            (2, "192.0.2.10", 45680, "198.51.100.20", 8013, 777),
            (5, "192.0.2.10", 45681, "198.51.100.20", 8085, 888),
            (5, "192.0.2.10", 45682, "198.51.100.20", 8013, 999),
        ])
        resolve = Mock(side_effect=lambda pid: {123: _PC_PATH, 456: _LD_PATH}.get(pid))
        actual = connections._connections_from_tcp_buffer(table, ctypes.sizeof(table), 8013, resolve)
        self.assertEqual(len(actual), 2)
        self.assertEqual({item.source for item in actual}, {"pc", "ldplayer"})
        self.assertEqual({item.local_port for item in actual}, {45678, 45679})
        self.assertEqual(resolve.call_count, 3)
        self.assertEqual(resolve.call_args_list[0].args, (123,))

    def test_invalid_table_size_count_and_unusable_address_are_rejected_or_skipped(self):
        table = _tcp_buffer([(5, "127.0.0.1", 45678, "198.51.100.20", 8013, 123)])
        self.assertEqual(connections._connections_from_tcp_buffer(
            table, ctypes.sizeof(table), 8013, lambda _: _PC_PATH), ())
        for size in (0, 3, ctypes.sizeof(table) + 1):
            with self.subTest(size=size):
                with self.assertRaisesRegex(OSError, "table size"):
                    connections._connections_from_tcp_buffer(table, size, 8013, lambda _: _PC_PATH)
        corrupt = ctypes.create_string_buffer(struct.pack("<I", 99), 4)
        with self.assertRaisesRegex(OSError, "row count"):
            connections._connections_from_tcp_buffer(corrupt, 4, 8013, lambda _: _PC_PATH)

    def test_non_windows_discovery_fails_before_loading_native_apis(self):
        with patch.object(connections.os, "name", "posix"):
            with self.assertRaisesRegex(OSError, "requires Windows"):
                find_game_connections()
        with self.assertRaisesRegex(ValueError, "game ports"):
            find_game_connections(443)


class CaptureDiscoveryTests(unittest.TestCase):
    def test_interfaces_normalize_filter_down_loopback_and_match_ip_uniquely(self):
        records = [
            ("{00112233-4455-6677-8899-aabbccddeeff}", "Ethernet", 1, ["192.0.2.10", "127.0.0.1"]),
            ("{11111111-2222-3333-4444-555555555555}", "Wi-Fi", 2, ["192.0.2.20"]),  # down
            ("{22222222-3333-4444-5555-666666666666}", "Loopback", 1, ["127.0.0.1"]),
            ("{33333333-4444-5555-6666-777777777777}", "VPN", 1, ["198.51.100.5"]),
        ]
        ifaces = connections._interfaces_from_adapter_records(records)
        self.assertEqual([i.friendly_name for i in ifaces], ["Ethernet", "VPN"])
        self.assertEqual(ifaces[0].device, r"\Device\NPF_{00112233-4455-6677-8899-AABBCCDDEEFF}")
        self.assertEqual(ifaces[0].ipv4_addresses, ("192.0.2.10",))
        self.assertIn("192.0.2.10", ifaces[0].label)
        self.assertEqual(match_interface_for_ip(ifaces, "192.0.2.10"), ifaces[0])
        self.assertIsNone(match_interface_for_ip(ifaces, "192.0.2.99"))

        dup = CaptureInterface(
            r"\Device\NPF_{99999999-4444-5555-6666-777777777777}",
            "Duplicate",
            ("192.0.2.10",),
        )
        self.assertIsNone(match_interface_for_ip((*ifaces, dup), "192.0.2.10"))

    def test_find_tshark_candidates_discovers_standard_and_portable_without_executing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prog = root / "ProgramFiles"
            std_tshark = prog / "Wireshark" / "tshark.exe"
            std_tshark.parent.mkdir(parents=True)
            std_tshark.write_bytes(b"")

            drive = root / "DriveE"
            port_tshark = drive / "WiresharkPortable64_4.6" / "WiresharkPortable64" / "App" / "Wireshark" / "tshark.exe"
            port_tshark.parent.mkdir(parents=True)
            port_tshark.write_bytes(b"")

            found = find_tshark_candidates(
                search_roots=(drive,),
                env={"ProgramFiles": str(prog), "PATH": ""},
            )
            self.assertEqual(found, (std_tshark.resolve(), port_tshark.resolve()))
