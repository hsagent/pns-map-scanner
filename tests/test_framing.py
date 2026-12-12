from __future__ import annotations

import unittest

from pns_map_scanner.framing import CandidateEnvelopeDecoder, CandidateFramingError


def _frame(body: bytes) -> bytes:
    header = bytearray(47)
    header[:2] = b"\x80 "
    header[4:8] = (len(body) + 39).to_bytes(4, "big")
    header[43:47] = len(body).to_bytes(4, "big")
    return bytes(header) + body


class CandidateEnvelopeDecoderTests(unittest.TestCase):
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
        for name in ("max_body_bytes", "max_chunk_bytes", "max_frames_per_feed"):
            for value in (0, -1, True, 1.5, "10"):
                with self.subTest(name=name, value=value):
                    with self.assertRaisesRegex(ValueError, "^Candidate framing limits must be positive integers$"):
                        CandidateEnvelopeDecoder(**{name: value})
        with self.assertRaisesRegex(ValueError, "^Candidate body limit exceeds the length field$"):
            CandidateEnvelopeDecoder(max_body_bytes=1 << 32)
