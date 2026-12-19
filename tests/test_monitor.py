from __future__ import annotations

from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
import zlib

from pns_map_scanner.connections import GameConnection
from pns_map_scanner.monitor import capture_environment, main, parser
from pns_map_scanner.storage import PlayerStore


INTERFACE = r"\Device\NPF_{01234567-89ab-cdef-0123-456789abcdef}"
CONNECTION = GameConnection("192.0.2.10", 50000, "198.51.100.10", 8013, 1)


def envelope(
    body: bytes, *, module_id: int = 0, command_id: int = 0, compressed: bool = False,
) -> bytes:
    header = bytearray(47)
    header[:2] = b"\x80 "
    header[4:8] = (len(body) + 39).to_bytes(4, "big")
    header[8:12] = (0x11223344).to_bytes(4, "big")
    header[12:16] = (0x55667788).to_bytes(4, "big")
    header[16:20] = module_id.to_bytes(4, "big")
    header[20:24] = command_id.to_bytes(4, "big")
    header[42] = 1 if compressed else 0
    header[43:47] = len(body).to_bytes(4, "big")
    return bytes(header) + body


def capture_line(payload: bytes, *, sequence: int = 100) -> bytes:
    return (f"1\t1.25\t198.51.100.10\t192.0.2.10\t8013\t50000\t{sequence}\t"
            f"{payload.hex()}\n").encode()


def payload_line(body: bytes, *, sequence: int = 100,
                 module_id: int = 0, command_id: int = 0) -> bytes:
    return capture_line(envelope(body, module_id=module_id, command_id=command_id),
                        sequence=sequence)


class FakeProcess:
    def __init__(self, data: bytes, *, code=0):
        self.stdout = BytesIO(data)
        self.code = code
        self.killed = False
        self.finished = False

    def poll(self):
        return self.code if self.finished else None

    def wait(self, timeout):
        self.finished = True
        return self.code

    def kill(self):
        self.killed = True


class StalledOutput:
    """An in-memory pipe that blocks after its finite initial output."""

    def __init__(self, data: bytes = b""):
        self._initial = BytesIO(data)
        self.entered = Event()
        self.release = Event()
        self.closed_event = Event()
        self.closed = False

    def readline(self, limit):
        line = self._initial.readline(limit)
        if line:
            return line
        self.entered.set()
        self.release.wait()
        return b""

    def close(self):
        self.closed = True
        self._initial.close()
        self.release.set()
        self.closed_event.set()


class StalledProcess(FakeProcess):
    def __init__(self, data: bytes = b""):
        super().__init__(b"")
        self.stdout = StalledOutput(data)

    def kill(self):
        super().kill()
        self.stdout.release.set()


class MonitorTests(unittest.TestCase):
    def test_parser_is_inert_and_requires_explicit_mode(self):
        with patch("pns_map_scanner.monitor.subprocess.Popen") as spawn:
            args = parser().parse_args(["--listen", "--duration", "0"])
            self.assertEqual(args.duration, 0)
            self.assertFalse(spawn.called)
            with patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    parser().parse_args([])

    def test_environment_is_isolated_without_modifying_parent(self):
        original = {"SSLKEYLOGFILE": "synthetic-key-path", "Wireshark_Config_Dir": "old",
                    "LUA_PATH": "old-lua", "PATH": "synthetic-path", "LOCALAPPDATA": "local"}
        with patch.dict(os.environ, original, clear=True):
            result = capture_environment("synthetic-config")
            self.assertEqual(result["WIRESHARK_CONFIG_DIR"], "synthetic-config")
            self.assertEqual(result["PATH"], "synthetic-path")
            self.assertFalse(any(key.upper() in {"SSLKEYLOGFILE", "LUA_PATH"} for key in result))
            self.assertEqual(dict(os.environ), {key.upper(): value for key, value in original.items()})

    def test_listing_reads_ownership_without_starting_capture_or_creating_files(self):
        output = StringIO()
        with patch("pns_map_scanner.monitor.find_game_connections", return_value=(CONNECTION,)) as find:
            with patch("pns_map_scanner.monitor.subprocess.Popen") as spawn, patch("sys.stdout", output):
                self.assertEqual(main(["--list-connections"]), 0)
        find.assert_called_once_with(8013)
        spawn.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())["remote_port"], 8013)

    def test_list_interfaces_outputs_devices_without_starting_capture(self):
        from pns_map_scanner.connections import CaptureInterface

        iface = CaptureInterface(INTERFACE, "Ethernet", ("192.0.2.10",))
        output = StringIO()
        with patch("pns_map_scanner.monitor.find_capture_interfaces", return_value=(iface,)):
            with patch("pns_map_scanner.monitor.subprocess.Popen") as spawn, patch("sys.stdout", output):
                self.assertEqual(main(["--list-interfaces"]), 0)
        spawn.assert_not_called()
        parsed = json.loads(output.getvalue())
        self.assertEqual(parsed["friendly_name"], "Ethernet")
        self.assertEqual(parsed["ipv4_addresses"], ["192.0.2.10"])

    def test_invalid_launch_settings_cannot_start_capture(self):
        for argv in (["--listen"], ["--listen", "--duration", "301"], ["--listen", "--duration", "-1"]):
            with self.subTest(argv=argv):
                with patch("pns_map_scanner.monitor.subprocess.Popen") as spawn, patch("sys.stdout", StringIO()):
                    self.assertEqual(main(argv), 2)
                    spawn.assert_not_called()

    def invoke(self, data, *, code=0, extra=(), reference_input=b"", child=None,
               expect_stdout_closed=True):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        executable = Path(temporary.name) / "tshark.exe"
        executable.write_bytes(b"synthetic placeholder, never executed")
        child = child if child is not None else FakeProcess(data, code=code)
        output = StringIO()
        configs = []
        commands = []

        def spawn(command, **kwargs):
            commands.append(command)
            configs.append(Path(kwargs["env"]["WIRESHARK_CONFIG_DIR"]))
            self.assertTrue(configs[-1].is_dir())
            return child

        with patch("pns_map_scanner.monitor.find_game_connection", return_value=CONNECTION):
            with patch("pns_map_scanner.monitor._create_capture_job", return_value=1) as job:
                with patch("pns_map_scanner.monitor.subprocess.Popen", side_effect=spawn), patch("sys.stdout", output), patch("sys.stdin") as input_stream:
                    input_stream.buffer = BytesIO(reference_input)
                    result = main(["--listen", "--tshark", str(executable), "--interface", INTERFACE, *extra],
                                  _dedicated_host=True)
        job.assert_called_once()
        self.assertEqual(child.stdout.closed, expect_stdout_closed)
        self.assertTrue(all(not config.exists() for config in configs))
        return result, output.getvalue(), child, commands

    def test_pinned_flow_is_checked_before_job_or_process_start(self):
        with patch("pns_map_scanner.monitor.find_game_connection", return_value=CONNECTION):
            with patch("pns_map_scanner.monitor._create_capture_job") as create_job:
                with patch("pns_map_scanner.monitor.subprocess.Popen") as spawn:
                    with tempfile.TemporaryDirectory() as directory, patch("sys.stdout", StringIO()):
                        executable = Path(directory) / "tshark.exe"
                        executable.write_bytes(b"synthetic")
                        args = ["--listen", "--tshark", str(executable), "--interface", INTERFACE,
                                "--expected-pid", "999", "--expected-local-ip", CONNECTION.local_ip,
                                "--expected-local-port", str(CONNECTION.local_port),
                                "--expected-remote-ip", CONNECTION.remote_ip]
                        self.assertEqual(main(args, _dedicated_host=True), 2)
        create_job.assert_not_called()
        spawn.assert_not_called()

    def test_matching_pin_allows_only_the_selected_connection(self):
        result, _, _, _ = self.invoke(b"", extra=(
            "--expected-pid", "1", "--expected-local-ip", CONNECTION.local_ip,
            "--expected-local-port", str(CONNECTION.local_port),
            "--expected-remote-ip", CONNECTION.remote_ip,
        ))
        self.assertEqual(result, 0)

    def test_invalid_reference_stops_before_job_capture_or_temporary_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "tshark.exe"
            executable.write_bytes(b"synthetic placeholder, never executed")
            output = StringIO()
            with patch("pns_map_scanner.monitor.find_game_connection", return_value=CONNECTION), \
                    patch("pns_map_scanner.monitor._create_capture_job") as job, \
                    patch("pns_map_scanner.monitor.subprocess.Popen") as spawn, \
                    patch("pns_map_scanner.monitor.tempfile.TemporaryDirectory") as profile, \
                    patch("sys.stdout", output), patch("sys.stdin") as source:
                source.buffer = BytesIO(b'{"token":"SyntheticSecret"}\n')
                result = main(["--listen", "--tshark", str(executable), "--interface", INTERFACE,
                               "--verify-reference-stdin"], _dedicated_host=True)
            self.assertEqual(result, 2)
            self.assertEqual(json.loads(output.getvalue()), {
                "status": "failed", "reason": "capture_or_candidate_framing_failed"})
            self.assertNotIn("SyntheticSecret", output.getvalue())
            job.assert_not_called()
            spawn.assert_not_called()
            profile.assert_not_called()

    def test_synthetic_capture_outputs_only_schema_and_cleans_child_and_config(self):
        result, output, child, commands = self.invoke(payload_line(b'{"players":[{"name":"SyntheticSecret"}]}'))
        self.assertEqual(result, 0)
        messages = [json.loads(item) for item in output.splitlines()]
        self.assertEqual([item["status"] for item in messages], ["listening", "schema", "summary"])
        self.assertIn("$.players[].name:string", messages[1]["paths"])
        self.assertEqual(messages[1]["route"], {"profile": "candidate_47_byte",
                         "status": "unconfirmed", "module_id": 0, "command_id": 0})
        self.assertNotIn("SyntheticSecret", output)
        self.assertEqual(messages[-1]["accepted"], 1)
        self.assertFalse(child.killed)
        self.assertNotIn("-w", commands[0])
        self.assertIn("duration:30", commands[0])
        self.assertEqual(messages[-1]["stop_reason"], "eof")

    def test_coalesced_routes_are_emitted_with_each_shape_and_its_check(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22,
                         player_name="SyntheticRouteSecret")
        bodies = [json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "serverId": server, "cityLevel": 22, "playerName": "SyntheticRouteSecret",
            "playerId": 987654321}}]}).encode() for server in (17, 18)]
        data = capture_line(
            envelope(bodies[0], module_id=0x89ABCDEF, command_id=0xFEDCBA98)
            + envelope(b'opaque ' + envelope(bodies[0], module_id=999, command_id=999),
                       module_id=888, command_id=888)
            + envelope(bodies[1], module_id=19, command_id=5))
        result, output, _, commands = self.invoke(data, extra=("--verify-reference-stdin",),
            reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        messages = list(map(json.loads, output.splitlines()))
        diagnostics = messages[1:-1]
        self.assertEqual([item["status"] for item in diagnostics],
                         ["schema", "city_verification", "schema", "city_verification",
                          "map_diagnostic"])
        self.assertEqual([(item["route"]["module_id"], item["route"]["command_id"])
                          for item in diagnostics],
                         [(0x89ABCDEF, 0xFEDCBA98), (0x89ABCDEF, 0xFEDCBA98),
                          (19, 5), (19, 5), (19, 5)])
        self.assertEqual(diagnostics[1]["verification"]["status"], "unique_match")
        self.assertEqual(diagnostics[3]["verification"]["status"], "no_match")
        self.assertEqual(diagnostics[4]["diagnostic"]["status"], "unique_name_xy")
        self.assertEqual(diagnostics[4]["diagnostic"]["inner_server_check"], "mismatch")
        for item in diagnostics:
            self.assertEqual(item["route"]["profile"], "candidate_47_byte")
            self.assertEqual(item["route"]["status"], "unconfirmed")
            self.assertNotIn("body", item)
            self.assertNotIn("header", item)
        self.assertEqual(messages[-1]["accepted"], 2)
        self.assertEqual(messages[-1]["frames"], 2)
        for private in ("SyntheticRouteSecret", "987654321", "287454020", "1432778632"):
            self.assertNotIn(private, output)
            self.assertNotIn(private, repr(commands))

    def test_map_diagnostic_output_keeps_success_unconfirmed_and_values_private(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22,
                         player_name="SyntheticMapSecret")
        entry = {"x": 123, "y": 456, "elemType": 2, "elemId": 987654321,
                 "content": {"playerName": "SyntheticMapSecret", "cityLevel": 22,
                             "serverId": 17, "playerId": 987654321}}
        bodies = [json.dumps({"result": result, "mapType": 0, "sid": 17,
                              "content": [entry]}).encode() for result in (0, -7)]
        data = capture_line(envelope(bodies[0], module_id=19, command_id=4)
                            + envelope(bodies[1], module_id=801, command_id=2))
        result, output, _, commands = self.invoke(data, extra=("--verify-reference-stdin",),
            reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        messages = list(map(json.loads, output.splitlines()))
        self.assertEqual([item["status"] for item in messages],
            ["listening", "schema", "city_verification", "map_diagnostic",
             "schema", "city_verification", "map_diagnostic", "summary"])
        diagnostics = [item for item in messages if item["status"] == "map_diagnostic"]
        self.assertEqual([item["diagnostic"]["route_kind"] for item in diagnostics],
                         ["worldmap_enter", "map_move"])
        for item in diagnostics:
            self.assertEqual(item["diagnostic"]["status"], "unique_name_xy")
            self.assertEqual(item["diagnostic"]["handler_success"], "unconfirmed")
            self.assertEqual(item["diagnostic"]["context_authority"], "unconfirmed")
            self.assertEqual(item["route"]["status"], "unconfirmed")
        for private in ("SyntheticMapSecret", "987654321"):
            self.assertNotIn(private, output)
            self.assertNotIn(private, repr(commands))

    def test_invalid_coalesced_suffix_emits_no_route_or_valid_body_prefix(self):
        data = capture_line(envelope(b'{"secret":"SyntheticRouteSecret"}',
                                     module_id=801, command_id=1) + b'broken')
        result, output, _, _ = self.invoke(data)
        self.assertEqual(result, 2)
        messages = list(map(json.loads, output.splitlines()))
        self.assertEqual([item["status"] for item in messages], ["listening", "failed", "summary"])
        self.assertEqual(messages[-1]["accepted"], 0)
        self.assertNotIn("route", output)
        self.assertNotIn("SyntheticRouteSecret", output)

    def test_internal_deadline_stops_silent_capture_and_still_cleans_and_summarizes(self):
        child = StalledProcess()
        self.addCleanup(child.stdout.release.set)

        def capture_clock():
            return 102.0 if child.stdout.entered.is_set() else 100.0

        with patch("pns_map_scanner.monitor.monotonic", side_effect=capture_clock):
            result, output, child, commands = self.invoke(
                b"", extra=("--duration", "1"), child=child)
        self.assertEqual(result, 0)
        self.assertTrue(child.stdout.entered.is_set())
        self.assertTrue(child.killed)
        self.assertTrue(child.finished)
        messages = list(map(json.loads, output.splitlines()))
        self.assertEqual([item["status"] for item in messages], ["listening", "stopped", "summary"])
        self.assertEqual(messages[1], {"status": "stopped", "reason": "duration_elapsed"})
        self.assertEqual(messages[-1]["stop_reason"], "duration_elapsed")
        self.assertEqual(messages[-1]["records"], 0)
        self.assertEqual(messages[-1]["pending_bytes"], 0)
        self.assertIn("duration:1", commands[0])

    def test_internal_deadline_after_output_preserves_accepted_and_pending_counts(self):
        from pns_map_scanner.stream import DiscoveryStream

        body = b'{"players":[]}'
        full = payload_line(body)
        # A subsequent incomplete envelope remains pending when the pipe stalls.
        partial = payload_line(body, sequence=100 + 47 + len(body))
        fields = partial.rstrip(b"\n").split(b"\t")
        fields[-1] = fields[-1][:20]
        child = StalledProcess(full + b"\t".join(fields) + b"\n")
        self.addCleanup(child.stdout.release.set)
        processed = Event()
        original_add_line = DiscoveryStream.add_line_events

        def observe_line(stream, line):
            result = original_add_line(stream, line)
            if stream.records == 2:
                processed.set()
            return result

        def capture_clock():
            return 102.0 if processed.is_set() and child.stdout.entered.is_set() else 100.0

        with patch("pns_map_scanner.monitor.monotonic", side_effect=capture_clock), \
                patch("pns_map_scanner.monitor.DiscoveryStream.add_line_events", new=observe_line):
            result, output, child, _ = self.invoke(b"", extra=("--duration", "1"), child=child)
        self.assertEqual(result, 0)
        self.assertTrue(child.stdout.entered.is_set())
        self.assertTrue(child.killed)
        messages = list(map(json.loads, output.splitlines()))
        summary = messages[-1]
        self.assertEqual(summary["status"], "summary")
        self.assertEqual(summary["stop_reason"], "duration_elapsed")
        self.assertEqual(summary["accepted"], 1)
        self.assertEqual(summary["records"], 2)
        self.assertEqual(summary["pending_bytes"], 10)

    def test_deadline_cleanup_does_not_close_pipe_while_reader_is_still_blocked(self):
        child = StalledProcess()
        # Model an inherited pipe writer that outlives the owned TShark process.
        child.kill = lambda: FakeProcess.kill(child)

        def capture_clock():
            return 102.0 if child.stdout.entered.is_set() else 100.0

        try:
            with patch("pns_map_scanner.monitor.monotonic", side_effect=capture_clock), \
                    patch("pns_map_scanner.monitor._CaptureOutputReader.JOIN_SECONDS", 0.01):
                result, output, child, _ = self.invoke(
                    b"", extra=("--duration", "1"), child=child, expect_stdout_closed=False)
            self.assertEqual(result, 0)
            self.assertTrue(child.stdout.entered.is_set())
            self.assertTrue(child.killed)
            self.assertTrue(child.finished)
            self.assertEqual(json.loads(output.splitlines()[-1])["stop_reason"], "duration_elapsed")
        finally:
            child.stdout.release.set()
            self.assertTrue(child.stdout.closed_event.wait(timeout=1))

    def test_opt_in_city_verification_never_outputs_reference_values(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22, player_name="SyntheticSecret")
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "serverId": 17, "cityLevel": 22, "playerName": "SyntheticSecret",
            "playerId": 987654321}}]}).encode()
        result, output, _, commands = self.invoke(payload_line(body),
            extra=("--verify-reference-stdin",), reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        checks = [item["verification"] for item in map(json.loads, output.splitlines())
                  if item["status"] == "city_verification"]
        self.assertEqual(checks[0]["status"], "unique_match")
        self.assertEqual(checks[0]["correspondence"]["status"], "unique_name_xy_level")
        self.assertEqual(checks[0]["correspondence"]["region_check"], "match")
        diagnostics = checks[0]["anchor_diagnostics"]
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["count"], 1)
        self.assertIn("outer_x:match", diagnostics[0]["comparisons"])
        self.assertIn("player_name:match", diagnostics[0]["comparisons"])
        for value in ("SyntheticSecret", "987654321"):
            self.assertNotIn(value, output)
            self.assertNotIn(value, repr(commands))

    def test_named_correspondence_is_emitted_without_promoting_missing_region(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22, player_name="SyntheticSecret")
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "cityLevel": 22, "playerName": "SyntheticSecret", "playerId": 987654321,
            "coords": [{"x": 123, "y": 456}]}}]}).encode()
        result, output, _, commands = self.invoke(payload_line(body),
            extra=("--verify-reference-stdin",), reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        verification = next(item["verification"] for item in map(json.loads, output.splitlines())
                            if item["status"] == "city_verification")
        self.assertEqual(verification["status"], "no_match")
        self.assertEqual(verification["entity_profile"], [])
        correspondence = verification["correspondence"]
        self.assertEqual(correspondence["status"], "unique_name_xy_level")
        self.assertEqual(correspondence["region_check"], "absent")
        self.assertIn("playerId:positive_integer", correspondence["entity_profile"])
        for value in ("SyntheticSecret", "987654321"):
            self.assertNotIn(value, output)
            self.assertNotIn(value, repr(commands))

    def test_map_profiles_stdout_has_only_types_and_cannot_supply_city_identity_or_region(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22, player_name="SyntheticMapSecret")
        body = json.dumps({
            "mapType": 1122334455, "mapId": "SyntheticMapContextSecret", "sid": 17,
            "content": [{"x": 123, "y": 456, "elemId": 987654321, "elemType": 2,
                         "content": {"cityLevel": 22, "playerName": "SyntheticMapSecret"}}],
        }).encode()
        result, output, _, commands = self.invoke(payload_line(body),
            extra=("--verify-reference-stdin",), reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        verification = next(item["verification"] for item in map(json.loads, output.splitlines())
                            if item["status"] == "city_verification")
        self.assertEqual(verification["status"], "no_match")
        correspondence = verification["correspondence"]
        self.assertEqual(correspondence["region_check"], "absent")
        self.assertEqual(correspondence["outer_element_profile"],
                         ["outer.elemId:number", "outer.elemType:number"])
        self.assertEqual(correspondence["map_context_profile"],
                         ["root.mapType:number", "root.mapId:string", "root.sid:number"])
        self.assertEqual(len(correspondence["identity_profile"]), 14)
        self.assertEqual(verification["id_observation"]["reason"], "invalid_player_id")
        self.assertEqual(verification["id_observation"]["observations"], 0)
        for private in ("SyntheticMapSecret", "SyntheticMapContextSecret", "1122334455", "987654321"):
            self.assertNotIn(private, output)
            self.assertNotIn(private, repr(commands))

    def test_flat_sibling_output_is_private_and_cannot_supply_missing_city_id(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22,
                         player_name="SyntheticFlatSecret")
        body = json.dumps({
            "content": [{"x": 123, "y": 456, "content": {
                "cityLevel": 22, "playerName": "SyntheticFlatSecret"}}],
            "SyntheticPrivateArrayKey": [{"x": 123, "y": 456,
                "playerName": "SyntheticFlatSecret", "playerId": 987654321,
                "serverId": 17}],
        }).encode()
        result, output, _, commands = self.invoke(payload_line(body),
            extra=("--verify-reference-stdin",),
            reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        verification = next(item["verification"] for item in map(json.loads, output.splitlines())
                            if item["status"] == "city_verification")
        self.assertEqual(verification["status"], "no_match")
        self.assertEqual(verification["correspondence"]["region_check"], "absent")
        flat = verification["flat_correspondence"]
        self.assertEqual(flat["status"], "unique_name_xy")
        self.assertEqual(flat["city_level_check"], "absent")
        self.assertIn("playerId:number", flat["identity_profile"])
        self.assertIn("serverId:number", flat["identity_profile"])
        observation = verification["id_observation"]
        self.assertEqual(observation["status"], "invalidated")
        self.assertEqual(observation["reason"], "invalid_player_id")
        self.assertEqual(observation["observations"], 0)
        for value in ("SyntheticFlatSecret", "SyntheticPrivateArrayKey", "987654321"):
            self.assertNotIn(value, output)
            self.assertNotIn(value, repr(commands))

    def test_id_observation_output_contains_only_session_labels_and_counts(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22, player_name="SyntheticSecret")
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "cityLevel": 22, "playerName": "SyntheticSecret",
            "playerId": 987654321}}]}).encode()
        data = (payload_line(body) + payload_line(body, sequence=100 + 47 + len(body))
                + payload_line(body + b" ", sequence=100 + 2 * (47 + len(body))))
        result, output, _, commands = self.invoke(data, extra=("--verify-reference-stdin",),
            reference_input=json.dumps(reference).encode() + b"\n")
        self.assertEqual(result, 0)
        observations = [item["verification"]["id_observation"]
                        for item in map(json.loads, output.splitlines())
                        if item["status"] == "city_verification"]
        self.assertEqual([item["status"] for item in observations],
                         ["insufficient", "insufficient", "unchanged"])
        self.assertEqual([item["observations"] for item in observations], [1, 1, 2])
        self.assertEqual(observations[1]["reason"], "duplicate_body")
        for item in observations:
            self.assertEqual(set(item), {"status", "observations", "reason", "region_context"})
            self.assertEqual(item["region_context"], "unconfirmed")
        for value in ("SyntheticSecret", "987654321"):
            self.assertNotIn(value, output)
            self.assertNotIn(value, repr(commands))

    def test_bad_line_kills_only_owned_process_and_reports_static_failure(self):
        result, output, child, _ = self.invoke(b"SyntheticSecret\n")
        self.assertEqual(result, 2)
        self.assertTrue(child.killed)
        self.assertNotIn("SyntheticSecret", output)
        self.assertIn('"status":"failed"', output)
        self.assertEqual(json.loads(output.splitlines()[-1])["stop_reason"], "failed")

    def test_capture_tool_failure_returns_nonzero(self):
        result, output, _, _ = self.invoke(b"", code=1)
        self.assertEqual(result, 2)
        self.assertIn('"accepted":0', output)

    def test_library_invocation_cannot_contain_calling_process_in_windows_job(self):
        with patch("pns_map_scanner.monitor._create_capture_job") as create_job:
            with patch("sys.stdout", StringIO()):
                self.assertEqual(main(["--listen"]), 2)
        create_job.assert_not_called()

    def test_monitor_decompresses_zlib_worldmap_enter_and_reports_summary_counters(self):
        reference = dict(server_id=17, x=123, y=456, city_level=22, player_name="SyntheticSecret")
        raw_enter = json.dumps({
            "result": 0, "mapType": 0, "mapId": 1, "sid": 17,
            "content": [{
                "x": 123, "y": 456, "elemType": 2, "elemId": 987654321,
                "content": {"cityLevel": 22, "playerName": "SyntheticSecret"},
            }],
        }).encode("utf-8")
        compressed_frame = envelope(zlib.compress(raw_enter), module_id=19, command_id=4, compressed=True)
        opaque_frame = envelope(b"opaque-binary-body", module_id=99, command_id=1, compressed=False)
        data = capture_line(compressed_frame + opaque_frame, sequence=100)
        result, output, _, _ = self.invoke(
            data, extra=("--verify-reference-stdin",),
            reference_input=json.dumps(reference).encode("utf-8") + b"\n",
        )
        self.assertEqual(result, 0)
        messages = [json.loads(line) for line in output.splitlines()]
        diag = next(m for m in messages if m["status"] == "map_diagnostic")["diagnostic"]
        self.assertEqual(diag["route_kind"], "worldmap_enter")
        self.assertEqual(diag["result_check"], "zero_success")
        self.assertEqual(diag["root_sid_check"], "match")
        self.assertEqual(diag["status"], "unique_name_xy")
        summary = messages[-1]
        self.assertEqual(summary["status"], "summary")
        self.assertEqual(summary["frames"], 1)
        self.assertEqual(summary["compressed_frames"], 1)
        self.assertEqual(summary["decompressed_frames"], 1)
        self.assertEqual(summary["opaque_frames"], 1)
        self.assertNotIn("SyntheticSecret", output)

    def test_monitor_ingests_worldmap_session_into_scanner_db_without_leaking_values(self):
        move_before = json.dumps({
            "result": 0,
            "content": [{
                "x": 100, "y": 200, "elemType": 2, "elemId": 1001,
                "content": {"cityLevel": 20, "playerName": "IgnoredBeforeEnter"},
            }],
        }).encode("utf-8")
        enter_body = json.dumps({
            "result": 0, "mapType": 0, "mapId": 1, "sid": 321,
            "content": [{
                "x": 111, "y": 222, "elemType": 2, "elemId": 2002,
                "content": {
                    "cityLevel": 35, "playerName": "SecretAlpha",
                    "unionId": 55, "shieldEnd": 1_800_000_000_000,
                    "hasShield": True, "hadFire": False,
                },
            }],
        }).encode("utf-8")
        move_after = json.dumps({
            "result": 0,
            "content": [{
                "x": 115, "y": 225, "elemType": 2, "elemId": 3003,
                "content": {
                    "cityLevel": 28, "playerName": "SecretBeta",
                    "shieldEnd": 0, "hasShield": False, "hadFire": True,
                },
            }],
        }).encode("utf-8")
        left_body = json.dumps({"result": 0}).encode("utf-8")
        move_after_left = json.dumps({
            "result": 0,
            "content": [{
                "x": 120, "y": 230, "elemType": 2, "elemId": 4004,
                "content": {"cityLevel": 19, "playerName": "IgnoredAfterLeft"},
            }],
        }).encode("utf-8")
        frames = (
            envelope(move_before, module_id=19, command_id=5)
            + envelope(zlib.compress(enter_body), module_id=19, command_id=4, compressed=True)
            + envelope(move_after, module_id=19, command_id=5)
            + envelope(left_body, module_id=19, command_id=6)
            + envelope(move_after_left, module_id=19, command_id=5)
        )
        data = capture_line(frames, sequence=100)
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "live-scanner.db"
            result, output, _, _ = self.invoke(data, extra=("--db", str(db_path)))
            self.assertEqual(result, 0)
            messages = [json.loads(line) for line in output.splitlines()]
            self.assertEqual(messages[0]["player_mapping"], "worldmap_session")
            ingest_events = [m for m in messages if m["status"] == "map_ingest"]
            self.assertEqual(
                [e["action"] for e in ingest_events],
                ["move_ignored_no_context", "enter_opened", "move_ingested", "left_closed", "move_ignored_no_context"],
            )
            summary = messages[-1]
            self.assertEqual(summary["map_ingest"]["inserted"], 2)
            self.assertEqual(summary["map_ingest"]["enter_opened"], 1)
            self.assertEqual(summary["map_ingest"]["move_ingested"], 1)
            self.assertEqual(summary["map_ingest"]["left_closed"], 1)
            self.assertEqual(summary["map_ingest"]["move_ignored_no_context"], 2)
            for secret in ("IgnoredBeforeEnter", "SecretAlpha", "SecretBeta", "IgnoredAfterLeft"):
                self.assertNotIn(secret, output)
            store = PlayerStore(db_path)
            rows = store.list_players()
            self.assertEqual(len(rows), 2)
            by_id = {row.player_id: row for row in rows}
            self.assertEqual(set(by_id), {"2002", "3003"})
            self.assertEqual(by_id["2002"].server_id, 321)
            self.assertEqual(by_id["2002"].player_name, "SecretAlpha")
            self.assertEqual(by_id["2002"].shield_end_ms, 1_800_000_000_000)
            self.assertEqual(by_id["3003"].server_id, 321)
            self.assertEqual(by_id["3003"].player_name, "SecretBeta")
            self.assertTrue(by_id["3003"].observed_had_fire)

    def test_monitor_accepts_uncompressed_frame_larger_than_64kib(self):
        # Verify stream/decoder limits accept >64 KiB raw bodies without disconnecting.
        big_entries = [
            {
                "x": 100 + idx, "y": 200, "elemType": 1, "elemId": 5000 + idx,
                "content": {"note": "X" * 350},
            }
            for idx in range(200)
        ]
        body = json.dumps({"result": 0, "content": big_entries}).encode("utf-8")
        self.assertGreater(len(body), 64 * 1024)
        raw = envelope(body, module_id=19, command_id=5, compressed=False)
        chunks = [raw[i:i + 1400] for i in range(0, len(raw), 1400)]
        seq = 100
        lines = []
        for chunk in chunks:
            lines.append(capture_line(chunk, sequence=seq))
            seq += len(chunk)
        result, output, _, _ = self.invoke(b"".join(lines))
        self.assertEqual(result, 0)
        summary = json.loads(output.splitlines()[-1])
        self.assertEqual(summary["status"], "summary")
        self.assertEqual(summary["accepted"], 1)
        self.assertEqual(summary["stop_reason"], "eof")
