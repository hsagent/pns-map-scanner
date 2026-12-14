from __future__ import annotations

from dataclasses import asdict, fields
import unittest
import json
import zlib

from pns_map_scanner.connections import GameConnection
from pns_map_scanner.stream import DiscoveryStream, DiscoveryStreamError, parse_payload_line
from pns_map_scanner.verification import CityReference


def frame(body: bytes, *, module_id: int = 0, command_id: int = 0) -> bytes:
    header = bytearray(47)
    header[:2] = b"\x80 "
    header[4:8] = (len(body) + 39).to_bytes(4, "big")
    header[8:12] = (0x11223344).to_bytes(4, "big")
    header[12:16] = (0x55667788).to_bytes(4, "big")
    header[16:20] = module_id.to_bytes(4, "big")
    header[20:24] = command_id.to_bytes(4, "big")
    header[43:47] = len(body).to_bytes(4, "big")
    return bytes(header) + body


def line(sequence: int, payload: bytes, *, source="198.51.100.10", port=8013) -> bytes:
    return f"1\t1.25\t{source}\t192.0.2.10\t{port}\t50000\t{sequence & 0xFFFFFFFF}\t{payload.hex()}\n".encode()


def make_stream(**limits):
    return DiscoveryStream(GameConnection("192.0.2.10", 50000, "198.51.100.10", 8013, 1), **limits)


class DiscoveryStreamTests(unittest.TestCase):
    def test_events_pair_coalesced_routes_shapes_and_optional_checks_without_bodies(self):
        stream = make_stream(reference=CityReference(17, 123, 456, 22, "SyntheticRouteSecret"))
        bodies = [json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "serverId": server, "cityLevel": 22, "playerName": "SyntheticRouteSecret",
            "playerId": 987654321}}]}).encode() for server in (17, 18)]
        result = stream.add_line_events(line(100,
            frame(bodies[0], module_id=801, command_id=1)
            + frame(bodies[1], module_id=19, command_id=5)))
        self.assertEqual([(event.route.module_id, event.route.command_id,
                           event.verification.status) for event in result],
                         [(801, 1, "unique_match"), (19, 5, "no_match")])
        self.assertEqual(result[0].shape, result[1].shape)
        self.assertEqual(len(stream.catalog.observations), 1)
        self.assertEqual(stream.catalog.observations[0].occurrences, 2)
        self.assertEqual(stream.verifications, tuple(event.verification for event in result))
        for event in result:
            self.assertEqual({field.name for field in fields(event)},
                             {"route", "shape", "verification", "map_diagnostic"})
        self.assertEqual([event.map_diagnostic.route_kind for event in result],
                         ["map_enter", "worldmap_move"])
        self.assertEqual([event.map_diagnostic.inner_server_check for event in result],
                         ["match", "mismatch"])
        self.assertNotIn("SyntheticRouteSecret", repr(result))
        self.assertNotIn("987654321", repr(result))
        with self.assertRaises(AttributeError):
            stream.verifications = ()
        stream.close()
        self.assertEqual(stream._events, ())

    def test_map_diagnostics_use_each_frame_and_never_merge_entries_or_previous_results(self):
        stream = make_stream(reference=CityReference(17, 123, 456, 22, "SyntheticMapSecret"))
        entry = {"x": 123, "y": 456, "elemType": 2, "elemId": 987654321,
                 "content": {"playerName": "SyntheticMapSecret", "cityLevel": 22,
                             "serverId": 17, "playerId": 987654321}}
        bodies = [json.dumps({"result": -7, "mapType": 0, "sid": 17,
                              "content": entries}).encode()
                  for entries in ([entry], [entry, {**entry, "elemType": 3}])]
        events = stream.add_line_events(line(100,
            frame(bodies[0], module_id=19, command_id=4)
            + frame(bodies[1], module_id=19, command_id=5)
            + frame(bodies[0], module_id=99, command_id=4)))
        first, second = (event.map_diagnostic for event in events[:2])
        self.assertEqual((first.status, first.matching_entries), ("unique_name_xy", 1))
        self.assertEqual((first.city_level_check, first.elem_type_check, first.player_id_check),
                         ("match", "castle_candidate", "match"))
        self.assertEqual((second.status, second.matching_entries), ("ambiguous_match", 2))
        self.assertEqual(second.player_id_check, "not_checked")
        self.assertEqual(second.context_status, "missing_context")
        self.assertIsNone(events[2].map_diagnostic)
        for diagnostic in (first, second):
            self.assertEqual(diagnostic.handler_success, "unconfirmed")
            self.assertEqual(diagnostic.context_authority, "unconfirmed")
        exported = repr([asdict(event) for event in events])
        for private in ("SyntheticMapSecret", "987654321"):
            self.assertNotIn(private, exported)
        stream.close()
        self.assertIsNone(stream._reference_city)
        self.assertEqual(stream._events, ())

    def test_map_route_without_reference_emits_only_bounded_observations(self):
        stream = make_stream()
        event, = stream.add_line_events(line(100, frame(
            b'{"result":0,"mapType":0,"sid":17,"content":[]}',
            module_id=801, command_id=2)))
        self.assertIsNone(event.verification)
        diagnostic = event.map_diagnostic
        self.assertEqual(diagnostic.status, "no_reference")
        self.assertEqual(diagnostic.result_check, "zero_success")
        self.assertEqual(diagnostic.root_sid_check, "no_reference")
        self.assertEqual(diagnostic.context_authority, "unconfirmed")
        stream.close()

    def test_event_split_retransmission_and_body_adapter_share_one_stream(self):
        stream = make_stream()
        data = frame(b'{"x":1}', module_id=0x89ABCDEF, command_id=0xFEDCBA98)
        self.assertEqual(stream.add_line_events(line(100, data[:30])), ())
        result = stream.add_line_events(line(130, data[30:]))
        self.assertEqual(len(result), 1)
        self.assertEqual((result[0].route.module_id, result[0].route.command_id),
                         (0x89ABCDEF, 0xFEDCBA98))
        self.assertIsNone(result[0].verification)
        self.assertEqual(stream.add_line_events(line(100, data)), ())
        self.assertEqual(stream._events, ())
        shape = stream.add_line(line(100 + len(data), frame(b'{"y":2}', module_id=19, command_id=4)))
        self.assertEqual(shape, (stream._events[0].shape,))
        self.assertEqual(stream.frames, 2)

    def test_candidate_routes_do_not_partition_existing_identity_baseline(self):
        stream = make_stream(reference=CityReference(17, 123, 456, 22, "Synthetic City"))
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "cityLevel": 22, "playerName": "Synthetic City", "playerId": 87654321}}]}).encode()
        first = frame(body, module_id=801, command_id=1)
        second = frame(body, module_id=19, command_id=5)
        events = stream.add_line_events(line(100, first + second))
        self.assertEqual(events[0].verification.id_observation.observations, 1)
        self.assertEqual(events[1].verification.id_observation.reason, "duplicate_body")
        self.assertEqual(events[1].verification.id_observation.observations, 1)
        self.assertEqual(events[1].route.status, "unconfirmed")
        stream.close()

    def test_framing_failure_clears_previous_events_without_emitting_valid_prefix(self):
        stream = make_stream()
        first = frame(b'{"x":1}', module_id=801, command_id=1)
        self.assertEqual(len(stream.add_line_events(line(100, first))), 1)
        with self.assertRaisesRegex(DiscoveryStreamError, "Candidate envelope framing failed"):
            stream.add_line_events(line(100 + len(first),
                frame(b'{"private":"SyntheticRouteSecret"}', module_id=19, command_id=4) + b'broken'))
        self.assertEqual(stream._events, ())
        self.assertEqual(stream.verifications, ())
        self.assertEqual(stream.catalog.accepted, 1)
        self.assertEqual(stream.frames, 1)
        self.assertEqual(stream.pending_bytes, 0)

    def test_connection_cannot_change_and_closed_stream_cannot_resume(self):
        stream = make_stream()
        connection = stream.connection
        with self.assertRaises(AttributeError):
            stream.connection = GameConnection("192.0.2.10", 50001, "198.51.100.10", 8013, 1)
        self.assertIs(stream.connection, connection)
        stream.add_line(line(100, frame(b'{"content":[]}')))
        accepted = stream.catalog.accepted
        stream.close()
        stream.close()
        with self.assertRaisesRegex(DiscoveryStreamError, "Discovery stream is closed"):
            stream.add_line(line(200, frame(b'{"content":[]}')))
        self.assertEqual(stream.catalog.accepted, accepted)

    def test_id_comparison_ignores_transport_and_message_replays(self):
        stream = make_stream(reference=CityReference(17, 123, 456, 22, "Synthetic City"))
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "cityLevel": 22, "playerName": "Synthetic City", "playerId": 87654321}}]}).encode()
        first, second = frame(body), frame(body + b" ")
        stream.add_line(line(100, first))
        self.assertEqual(stream.verifications[0].id_observation.status, "insufficient")
        stream.add_line(line(100, first))
        self.assertEqual(stream.verifications, ())
        sequence = 100 + len(first)
        stream.add_line(line(sequence, first))
        self.assertEqual(stream.verifications[0].id_observation.reason, "duplicate_body")
        sequence += len(first)
        stream.add_line(line(sequence, second))
        self.assertEqual(stream.verifications[0].id_observation.status, "unchanged")
        self.assertEqual(stream.verifications[0].id_observation.observations, 2)
        self.assertEqual(stream.verifications[0].id_observation.region_context, "unconfirmed")
        stream.add_line(line(sequence + len(second), first))
        self.assertEqual(stream.verifications[0].id_observation.observations, 2)
        self.assertEqual(stream.verifications[0].id_observation.reason, "duplicate_body")
        stream.close()

    def test_invalid_json_after_sync_invalidates_comparison_without_recovery(self):
        stream = make_stream(reference=CityReference(17, 123, 456, 22, "Synthetic City"))
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "serverId": 17, "cityLevel": 22,
            "playerName": "Synthetic City", "playerId": 87654321}}]}).encode()
        first, invalid = frame(body), frame(b"{invalid")
        stream.add_line(line(100, first))
        stream.add_line(line(100 + len(first), invalid))
        result = stream.verifications[0]
        self.assertEqual(result.status, "invalid_json")
        self.assertEqual(result.id_observation.status, "invalidated")
        self.assertEqual(result.id_observation.reason, "invalid_json")
        stream.add_line(line(100 + len(first) + len(invalid), first))
        self.assertEqual(stream.verifications[0].id_observation, result.id_observation)
        stream.close()

    def test_close_and_flow_failure_release_session_and_anchors(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                reference = CityReference(17, 123, 456, 22, "Synthetic City")
                stream = make_stream(reference=reference)
                session = stream._verification_session
                body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
                    "cityLevel": 22, "playerName": "Synthetic City",
                    "playerId": 87654321}}]}).encode()
                stream.add_line(line(100, frame(body)))
                self.assertEqual(session.summary.observations, 1)
                self.assertTrue(session._digests)
                if fail:
                    with self.assertRaises(DiscoveryStreamError):
                        stream.add_line(line(200, b"x", source="198.51.100.11"))
                else:
                    stream.close()
                self.assertIsNone(stream._verification_session)
                self.assertIsNone(stream._reference_city)
                self.assertEqual(stream.verifications, ())
                self.assertIsNone(session._player_id)
                self.assertIsNone(session._reference)
                self.assertEqual(session._digests, set())
                with self.assertRaisesRegex(ValueError, "Verification session is closed"):
                    session.verify(body)
                replacement = make_stream(reference=reference)
                replacement.add_line(line(100, frame(body)))
                self.assertEqual(replacement.verifications[0].id_observation.status, "insufficient")
                replacement.close()

    def test_reference_checks_use_completed_frames_and_release_reference_on_close(self):
        reference = CityReference(17, 123, 456, 22, "Synthetic City")
        stream = make_stream(reference=reference)
        body = json.dumps({"content": [{"x": 123, "y": 456, "content": {
            "serverId": 17, "cityLevel": 22, "playerName": "Synthetic City"}}]}).encode()
        data = frame(body)
        stream.add_line(line(100, data[:60]))
        self.assertEqual(stream.verifications, ())
        stream.add_line(line(160, data[60:]))
        self.assertEqual(stream.verifications[0].status, "unique_match")
        self.assertNotIn("Synthetic City", repr(stream.verifications))
        stream.add_line(line(100, data))
        self.assertEqual(stream.verifications, ())
        stream.close()
        self.assertIsNone(stream._reference_city)
        self.assertEqual(stream.verifications, ())

    def test_default_stream_does_not_run_value_verification(self):
        stream = make_stream()
        stream.add_line(line(100, frame(b'{"content":[]}')))
        self.assertEqual(stream.verifications, ())

    def test_integration_split_frames_and_catalog_dedup(self):
        stream = make_stream()
        first = frame(b'{"players":[{"id":1,"x":2}]}')
        for offset in range(0, len(first), 7):
            stream.add_line(line(100 + offset, first[offset:offset + 7]))
        self.assertTrue(stream.synchronized)
        second = frame(b'{"players":[{"id":9,"x":8}]}')
        result = stream.add_line(line(100 + len(first), second))
        self.assertEqual(len(result), 1)
        self.assertEqual(stream.frames, 2)
        self.assertEqual(len(stream.catalog.observations), 1)
        self.assertEqual(stream.catalog.observations[0].occurrences, 2)
        self.assertEqual(stream.pending_bytes, 0)

    def test_starting_suffix_never_becomes_plain_json_root(self):
        stream = make_stream()
        suffix = b'{"players":[{"id":123}]},"remaining":true}'
        self.assertEqual(stream.add_line(line(100, suffix)), ())
        self.assertFalse(stream.synchronized)
        result = stream.add_line(line(100 + len(suffix), frame(b'{"x":1}')))
        self.assertEqual(len(result), 1)
        self.assertNotIn("players", repr(result))
        self.assertEqual(stream.skipped_prefix_bytes, len(suffix))

    def test_out_of_order_tcp_before_and_after_sync_is_reassembled(self):
        stream = make_stream()
        data = frame(b'{"players":[]}')
        stream.add_line(line(120, data[20:]))
        result = stream.add_line(line(100, data[:20]))
        self.assertEqual(len(result), 1)
        next_sequence = 100 + len(data)
        stream.add_line(line(next_sequence + 20, data[20:]))
        self.assertGreater(stream.pending_bytes, 0)
        self.assertEqual(len(stream.add_line(line(next_sequence, data[:20]))), 1)

    def test_initial_opaque_frame_is_skipped_whole_without_nested_frame_promotion(self):
        stream = make_stream()
        opaque = frame(b'opaque prefix ' + frame(b'{"players":[]}') + b' suffix')
        result = stream.add_line(line(100, opaque + frame(b'{"x":1}')))
        self.assertEqual(len(result), 1)
        self.assertNotIn("players", repr(result))
        self.assertEqual(stream.skipped_prefix_bytes, len(opaque))

    def test_partial_candidate_body_is_not_searched_for_nested_binary_frame(self):
        stream = make_stream()
        body = b'opaque prefix ' + frame(b'{"players":[]}') + b' missing tail'
        data = frame(body)
        result = stream.add_line(line(100, data[:-13]))
        self.assertEqual(result, ())
        self.assertFalse(stream.synchronized)
        self.assertEqual(stream.catalog.accepted, 0)

    def test_duplicate_and_partial_retransmissions_do_not_duplicate_shapes(self):
        stream = make_stream()
        data = frame(b'{"id":1}')
        stream.add_line(line(100, data))
        self.assertEqual(stream.add_line(line(100, data)), ())
        following = frame(b'{"x":2}')
        self.assertEqual(len(stream.add_line(line(100 + len(data) - 5, data[-5:] + following))), 1)
        self.assertEqual(stream.catalog.accepted, 2)

    def test_pending_overlap_conflict_fails_closed_and_clears_bytes(self):
        stream = make_stream()
        stream.add_line(line(100, b"synthetic"))
        with self.assertRaisesRegex(DiscoveryStreamError, "^Conflicting TCP overlap$"):
            stream.add_line(line(100, b"different"))
        self.assertTrue(stream.failed)
        self.assertEqual(stream.pending_bytes, 0)
        with self.assertRaisesRegex(DiscoveryStreamError, "requires restart"):
            stream.add_line(line(100, frame(b'{}')))

    def test_conflicting_overlap_already_fed_to_decoder_is_rejected(self):
        for complete in (False, True):
            with self.subTest(complete=complete):
                stream = make_stream()
                first = frame(b'{"id":1}')
                stream.add_line(line(100, first))
                next_sequence = 100 + len(first)
                second = frame(b'{"x":2}')
                stream.add_line(line(next_sequence, second if complete else second[:20]))
                changed = bytearray(second)
                changed[10] ^= 1
                with self.assertRaisesRegex(DiscoveryStreamError, "Conflicting TCP overlap"):
                    stream.add_line(line(next_sequence, bytes(changed)))
                self.assertEqual(stream.pending_bytes, 0)
                self.assertEqual(stream._history, b"")

    def test_exact_flow_mismatch_and_malformed_lines_fail_without_values(self):
        for payload in (line(100, frame(b'{}'), source="198.51.100.11"), b"SyntheticSecret\n"):
            with self.subTest(size=len(payload)):
                stream = make_stream()
                with self.assertRaises(DiscoveryStreamError) as error:
                    stream.add_line(payload)
                self.assertTrue(stream.failed)
                self.assertEqual(stream.pending_bytes, 0)
                self.assertNotIn("SyntheticSecret", str(error.exception))

    def test_capture_gap_is_not_skipped_to_later_frame(self):
        stream = make_stream()
        data = frame(b'{"x":1}')
        stream.add_line(line(100, data))
        self.assertEqual(stream.add_line(line(100 + len(data) + 7, frame(b'{"id":2}'))), ())
        self.assertEqual(stream.catalog.accepted, 1)
        self.assertGreater(stream.pending_bytes, 0)

    def test_sequence_wrap_is_continuous(self):
        stream = make_stream()
        data = frame(b'{"x":1}')
        start = (1 << 32) - 10
        stream.add_line(line(start, data[:20]))
        result = stream.add_line(line(start + 20, data[20:]))
        self.assertEqual(len(result), 1)
        self.assertEqual(stream.pending_bytes, 0)

    def test_byte_and_segment_budgets_clear_raw_state(self):
        for limits, payloads in (
            ({"max_pending_bytes": 3}, [(100, b"four")]),
            ({"max_segments": 1}, [(100, b"a"), (102, b"b")]),
        ):
            with self.subTest(limits=limits):
                stream = make_stream(**limits)
                with self.assertRaisesRegex(DiscoveryStreamError, "buffering limit"):
                    for sequence, payload in payloads:
                        stream.add_line(line(sequence, payload))
                self.assertEqual(stream.pending_bytes, 0)
                self.assertTrue(stream.failed)

    def test_invalid_json_after_sync_is_rejected_whole_without_losing_catalog(self):
        stream = make_stream()
        first = frame(b'{"x":1}')
        stream.add_line(line(100, first))
        bad = frame(b'{"outer":{"id":2}')
        result = stream.add_line(line(100 + len(first), bad))
        self.assertEqual(result[0].error, "invalid_json")
        self.assertEqual(result[0].paths, ())
        self.assertEqual(stream.catalog.accepted, 1)
        self.assertEqual(stream.catalog.rejected, 1)
        self.assertFalse(stream.failed)

    def test_close_drops_only_pending_bytes(self):
        stream = make_stream()
        data = frame(b'{"x":1}')
        stream.add_line(line(100, data))
        stream.add_line(line(100 + len(data), frame(b'{}')[:10]))
        stream.close()
        self.assertEqual(stream.pending_bytes, 0)
        self.assertEqual(stream.catalog.accepted, 1)

    def test_record_repr_and_errors_do_not_expose_payload(self):
        record = parse_payload_line(line(100, b"SyntheticSecret"))
        self.assertNotIn("SyntheticSecret", repr(record))
        for value in (b"", b"secret" * 30001, line(100, b'{}').replace(b"1.25", b"nan"),
                      line(100, b'{}').replace(b"7b7d", b"zzzz")):
            with self.subTest(size=len(value)):
                with self.assertRaisesRegex(ValueError, "^Invalid capture line$"):
                    parse_payload_line(value)

    def test_initial_sync_and_counters_survive_close_for_compressed_enter_frame(self):
        raw_body = json.dumps({
            "result": 0, "mapType": 0, "mapId": 1, "sid": 17, "content": [],
        }).encode("utf-8")
        compressed = zlib.compress(raw_body)
        header = bytearray(47)
        header[:2] = b"\x80 "
        header[4:8] = (len(compressed) + 39).to_bytes(4, "big")
        header[16:20] = (19).to_bytes(4, "big")
        header[20:24] = (4).to_bytes(4, "big")
        header[42] = 1
        header[43:47] = len(compressed).to_bytes(4, "big")
        stream = make_stream()
        events = stream.add_line_events(line(100, b"junk-prefix" + bytes(header) + compressed))
        self.assertEqual(len(events), 1)
        self.assertEqual(stream.skipped_prefix_bytes, len(b"junk-prefix"))
        self.assertEqual(events[0].route.module_id, 19)
        self.assertEqual(events[0].route.command_id, 4)
        self.assertEqual(events[0].map_diagnostic.route_kind, "worldmap_enter")
        self.assertEqual(events[0].map_diagnostic.result_check, "zero_success")
        stream.close()
        self.assertEqual(stream.compressed_frames, 1)
        self.assertEqual(stream.decompressed_frames, 1)
        self.assertEqual(stream.opaque_frames, 0)
