from __future__ import annotations

import unittest
import zlib

from pns_map_scanner.framing import (
    CandidateEnvelopeDecoder, CandidateFramingError, CandidateRoute,
    decompress_candidate_body, parse_candidate_header,
)


def _frame(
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


class CandidateEnvelopeDecoderTests(unittest.TestCase):
    def test_routed_frames_preserve_unsigned_offset_fields_at_every_split(self) -> None:
        body = b'{"private":"SyntheticRouteSecret"}'
        frame = _frame(body, module_id=0x89ABCDEF, command_id=0xFEDCBA98)
        for boundary in range(1, len(frame)):
            with self.subTest(boundary=boundary):
                decoder = CandidateEnvelopeDecoder()
                self.assertEqual(decoder.feed_routed(frame[:boundary]), ())
                result = decoder.feed_routed(frame[boundary:])
                self.assertEqual(len(result), 1)
                self.assertEqual(result[0].body, body)
                self.assertEqual(result[0].route.module_id, 0x89ABCDEF)
                self.assertEqual(result[0].route.command_id, 0xFEDCBA98)
                self.assertEqual(result[0].route.profile, "candidate_47_byte")
                self.assertEqual(result[0].route.status, "unconfirmed")
                self.assertNotIn("SyntheticRouteSecret", repr(result))
                self.assertNotIn(str(0x89ABCDEF), repr(result[0].route))

    def test_routed_coalescing_opaque_and_partial_tail_keep_pairs(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        first, second = b'{"value":1}', b'{"value":2}'
        tail = _frame(second, module_id=19, command_id=5)
        result = decoder.feed_routed(
            _frame(first, module_id=801, command_id=1)
            + _frame(b'opaque ' + _frame(b'{}', module_id=999, command_id=999),
                     module_id=888, command_id=888)
            + tail[:50]
        )
        self.assertEqual([(item.route.module_id, item.route.command_id, item.body)
                          for item in result], [(801, 1, first)])
        result = decoder.feed_routed(tail[50:])
        self.assertEqual([(item.route.module_id, item.route.command_id, item.body)
                          for item in result], [(19, 5, second)])
        self.assertEqual(decoder.opaque_frames, 1)
        self.assertEqual(decoder.pending_bytes, 0)

    def test_body_adapter_and_routed_calls_share_one_consuming_decoder(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        data = _frame(b'{"first":true}', module_id=801, command_id=2)
        self.assertEqual(decoder.feed(data[:25]), ())
        routed = decoder.feed_routed(data[25:])
        self.assertEqual((routed[0].route.module_id, routed[0].body),
                         (801, b'{"first":true}'))
        self.assertEqual(decoder.feed(_frame(b'[]', module_id=19, command_id=4)), (b'[]',))
        self.assertEqual(decoder.feed_routed(b''), ())

    def test_later_invalid_header_returns_no_routed_prefix_and_clears_state(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        with self.assertRaisesRegex(CandidateFramingError, "^Invalid candidate envelope header$"):
            decoder.feed_routed(_frame(b'{"secret":"SyntheticRouteSecret"}',
                                       module_id=801, command_id=1) + b'broken')
        self.assertTrue(decoder.failed)
        self.assertEqual(decoder.pending_bytes, 0)

    def test_pure_header_parser_rejects_partial_and_inconsistent_headers(self) -> None:
        data = _frame(b'{}', module_id=801, command_id=2)
        header = parse_candidate_header(data[:47], max_body_bytes=2)
        self.assertEqual(header.body_size, 2)
        self.assertEqual((header.route.module_id, header.route.command_id), (801, 2))
        with self.assertRaisesRegex(CandidateFramingError, "^Invalid candidate envelope header$"):
            parse_candidate_header(data[:46], max_body_bytes=2)
        changed = bytearray(data[:47])
        changed[7] ^= 1
        with self.assertRaisesRegex(CandidateFramingError, "^Inconsistent candidate envelope lengths$"):
            parse_candidate_header(changed, max_body_bytes=2)
        with self.assertRaisesRegex(CandidateFramingError, "^Candidate body exceeds the byte limit$"):
            parse_candidate_header(data[:47], max_body_bytes=1)

    def test_route_width_extremes_and_constructor_rejects_non_uint32_values(self) -> None:
        result = CandidateEnvelopeDecoder().feed_routed(
            _frame(b'{}', module_id=0, command_id=0xFFFFFFFF)
            + _frame(b'[]', module_id=0xFFFFFFFF, command_id=0))
        self.assertEqual([(item.route.module_id, item.route.command_id) for item in result],
                         [(0, 0xFFFFFFFF), (0xFFFFFFFF, 0)])
        for value in (True, False, -1, 1 << 32, 1.5, "1", None):
            for module_id, command_id in ((value, 0), (0, value)):
                with self.subTest(module_id=module_id, command_id=command_id):
                    with self.assertRaisesRegex(ValueError,
                            "^Candidate route fields must be unsigned 32-bit integers$"):
                        CandidateRoute(module_id, command_id)
        route = CandidateRoute(0, 0)
        with self.assertRaises(AttributeError):
            route.profile = "confirmed"
        with self.assertRaises(TypeError):
            CandidateRoute(0, 0, profile="confirmed")

    def test_pure_header_parser_validates_limit_configuration(self) -> None:
        header = _frame(b'{}')[:47]
        for value in (0, -1, True, False, 1.5, "2", None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError,
                        "^Candidate body limit must be a positive integer$"):
                    parse_candidate_header(header, max_body_bytes=value)
        with self.assertRaisesRegex(ValueError, "^Candidate body limit exceeds the length field$"):
            parse_candidate_header(header, max_body_bytes=(1 << 32) - 39)
        self.assertEqual(parse_candidate_header(header,
                         max_body_bytes=(1 << 32) - 40).body_size, 2)

    def test_header_and_body_may_be_split_at_every_boundary(self) -> None:
        body = b'{"synthetic":[1,2]}'
        frame = _frame(body)
        for boundary in range(1, len(frame)):
            with self.subTest(boundary=boundary):
                decoder = CandidateEnvelopeDecoder()
                self.assertEqual(decoder.feed(frame[:boundary]), ())
                self.assertEqual(decoder.feed(frame[boundary:]), (body,))
                self.assertEqual(decoder.pending_bytes, 0)
                self.assertFalse(decoder.failed)

    def test_coalesced_frames_and_partial_next_frame(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        first, second, third = b'{}', b' [true] ', b'{"next":null}'
        tail = _frame(third)
        self.assertEqual(
            decoder.feed(_frame(first) + _frame(second) + tail[:49]),
            (first, second),
        )
        self.assertEqual(decoder.pending_bytes, 49)
        self.assertEqual(decoder.feed(tail[49:]), (third,))

    def test_utf8_split_is_preserved_without_decoding_in_transport(self) -> None:
        body = '{"name":"Синтетика 🌍"}'.encode("utf-8")
        frame = _frame(body)
        decoder = CandidateEnvelopeDecoder()
        actual: list[bytes] = []
        for byte in frame:
            actual.extend(decoder.feed(bytes((byte,))))
        self.assertEqual(actual, [body])

    def test_opaque_frames_are_discarded_without_nested_json_search(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        opaque = b'binary prefix {"players":[{"id":123}]} trailing'
        self.assertEqual(decoder.feed(_frame(opaque) + _frame(b'{}')), (b'{}',))
        self.assertEqual(decoder.opaque_frames, 1)
        self.assertEqual(decoder.pending_bytes, 0)

    def test_empty_and_scalar_bodies_are_opaque(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        self.assertEqual(
            decoder.feed(_frame(b'') + _frame(b'  ') + _frame(b'123') + _frame(b'"text"')),
            (),
        )
        self.assertEqual(decoder.opaque_frames, 4)

    def test_partial_root_does_not_promote_nested_object(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        body = b'{"outer":{"players":[{"id":123}]},"end":true}'
        frame = _frame(body)
        split = frame.index(b'},"end"') + 1
        self.assertEqual(decoder.feed(frame[:split]), ())
        self.assertGreater(decoder.pending_bytes, 0)
        self.assertEqual(decoder.feed(frame[split:]), (body,))

    def test_malformed_json_is_only_a_candidate_for_caller_validation(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        body = b'{"incomplete":'
        self.assertEqual(decoder.feed(_frame(body)), (body,))

    def test_plain_json_and_invalid_header_fail_without_resynchronizing(self) -> None:
        for chunk in (b'{}', b'prefix' + _frame(b'{}'), b'\x80X' + bytes(45)):
            with self.subTest(chunk_size=len(chunk)):
                decoder = CandidateEnvelopeDecoder()
                with self.assertRaisesRegex(CandidateFramingError, "^Invalid candidate envelope header$"):
                    decoder.feed(chunk)
                self.assertTrue(decoder.failed)
                self.assertEqual(decoder.pending_bytes, 0)
                with self.assertRaisesRegex(CandidateFramingError, "^Candidate decoder requires reset$"):
                    decoder.feed(_frame(b'{}'))

    def test_inconsistent_lengths_do_not_emit_nested_body(self) -> None:
        frame = bytearray(_frame(b'{"players":[]}'))
        frame[4:8] = (123456).to_bytes(4, "big")
        decoder = CandidateEnvelopeDecoder()
        with self.assertRaisesRegex(CandidateFramingError, "^Inconsistent candidate envelope lengths$"):
            decoder.feed(bytes(frame))
        self.assertTrue(decoder.failed)
        self.assertEqual(decoder.pending_bytes, 0)

    def test_body_limit_is_checked_before_waiting_for_declared_body(self) -> None:
        decoder = CandidateEnvelopeDecoder(max_body_bytes=3)
        with self.assertRaisesRegex(CandidateFramingError, "^Candidate body exceeds the byte limit$"):
            decoder.feed(_frame(b'{123}')[0:47])
        self.assertEqual(decoder.pending_bytes, 0)
        self.assertTrue(decoder.failed)

    def test_chunk_limit_clears_already_pending_bytes(self) -> None:
        decoder = CandidateEnvelopeDecoder(max_chunk_bytes=10)
        self.assertEqual(decoder.feed(_frame(b'{}')[:10]), ())
        with self.assertRaisesRegex(CandidateFramingError, "^Candidate chunk exceeds the byte limit$"):
            decoder.feed(b'synthetic secret not included in the error')
        self.assertEqual(decoder.pending_bytes, 0)
        self.assertTrue(decoder.failed)

    def test_frame_limit_counts_opaque_frames_too(self) -> None:
        decoder = CandidateEnvelopeDecoder(max_frames_per_feed=2)
        with self.assertRaisesRegex(CandidateFramingError, "^Candidate frame count exceeds the feed limit$"):
            decoder.feed(_frame(b'opaque') + _frame(b'{}') + _frame(b'[]'))
        self.assertTrue(decoder.failed)
        self.assertEqual(decoder.pending_bytes, 0)

    def test_exact_body_chunk_and_frame_limits_are_accepted(self) -> None:
        frame = _frame(b'{}')
        decoder = CandidateEnvelopeDecoder(
            max_body_bytes=2, max_chunk_bytes=len(frame), max_frames_per_feed=1,
        )
        self.assertEqual(decoder.feed(frame), (b'{}',))
        self.assertEqual(decoder.feed(frame), (b'{}',))
        self.assertEqual(decoder.feed(b''), ())

    def test_reset_discards_pending_and_failed_state_and_counters(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        decoder.feed(_frame(b'opaque'))
        decoder.feed(_frame(b'{}')[:20])
        decoder.reset()
        self.assertEqual(decoder.pending_bytes, 0)
        self.assertEqual(decoder.opaque_frames, 0)
        with self.assertRaises(CandidateFramingError):
            decoder.feed(b'not an envelope')
        decoder.reset()
        self.assertFalse(decoder.failed)
        self.assertEqual(decoder.feed(_frame(b'{}')), (b'{}',))

    def test_invalid_chunk_type_fails_closed(self) -> None:
        decoder = CandidateEnvelopeDecoder()
        with self.assertRaisesRegex(CandidateFramingError, "^Candidate chunk must be bytes$"):
            decoder.feed("synthetic secret")  # type: ignore[arg-type]
        self.assertTrue(decoder.failed)
        self.assertEqual(decoder.pending_bytes, 0)

    def test_limit_configuration_rejects_zero_negative_bool_and_nonintegers(self) -> None:
        for name in ("max_body_bytes", "max_chunk_bytes", "max_frames_per_feed", "max_decompressed_bytes"):
            for value in (0, -1, True, 1.5, "10"):
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(ValueError, "^Candidate framing limits must be positive integers$"):
                        CandidateEnvelopeDecoder(**{name: value})
        with self.assertRaisesRegex(ValueError, "^Candidate body limit exceeds the length field$"):
            CandidateEnvelopeDecoder(max_body_bytes=1 << 32)

    def test_zlib_compressed_frame_is_decompressed_and_routed_across_splits(self) -> None:
        raw_body = b'{"result":0,"sid":17,"content":[{"x":1,"y":2}]}'
        compressed_body = zlib.compress(raw_body)
        frame = _frame(compressed_body, module_id=19, command_id=4, compressed=True)
        header = parse_candidate_header(frame[:47], max_body_bytes=1024)
        self.assertTrue(header.compressed)
        for boundary in (1, 42, 43, 47, len(frame) - 1):
            with self.subTest(boundary=boundary):
                decoder = CandidateEnvelopeDecoder()
                self.assertEqual(decoder.feed_routed(frame[:boundary]), ())
                result = decoder.feed_routed(frame[boundary:])
                self.assertEqual(len(result), 1)
                self.assertEqual(result[0].body, raw_body)
                self.assertEqual((result[0].route.module_id, result[0].route.command_id), (19, 4))
                self.assertEqual(decoder.compressed_frames, 1)
                self.assertEqual(decoder.decompressed_frames, 1)
                self.assertEqual(decoder.opaque_frames, 0)
                decoder.reset()
                self.assertEqual(decoder.compressed_frames, 0)
                self.assertEqual(decoder.decompressed_frames, 0)

    def test_compressed_oversized_malformed_or_trailing_bodies_become_opaque(self) -> None:
        oversized = zlib.compress(b'{"pad":"' + b'a' * 2048 + b'"}')
        malformed = b'\x78\x9cnot-valid-zlib'
        trailing = zlib.compress(b'{"ok":true}') + b'trailing'
        non_json = zlib.compress(b'plain text body')
        decoder = CandidateEnvelopeDecoder(max_decompressed_bytes=128)
        for payload in (oversized, malformed, trailing, non_json):
            self.assertEqual(
                decoder.feed_routed(_frame(payload, module_id=19, command_id=4, compressed=True)),
                (),
            )
        self.assertEqual(decoder.compressed_frames, 4)
        self.assertEqual(decoder.decompressed_frames, 0)
        self.assertEqual(decoder.opaque_frames, 4)
        self.assertFalse(decoder.failed)
        self.assertIsNone(decompress_candidate_body(b"", max_decompressed_bytes=128))
        with self.assertRaises(ValueError):
            decompress_candidate_body(b"x", max_decompressed_bytes=0)
