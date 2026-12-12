"""Opt-in decoder for a candidate server envelope, not a map protocol proof.

The 47-byte envelope was observed in other game messages. Its use for map
messages still needs verification. Feed only ordered, continuous bytes from
one server-to-client stream, starting at an envelope boundary. This module
does not perform TCP reassembly, find boundaries, or recover after gaps.
"""

from __future__ import annotations


class CandidateFramingError(ValueError):
    """A static, payload-free framing failure requiring an explicit reset."""


class CandidateEnvelopeDecoder:
    """Decode an explicitly selected candidate framing on a continuous stream.

    Returned JSON-looking bodies are transient bytes, not parsed records. A
    caller must validate each complete body as one UTF-8 JSON root. Bodies
    whose first non-whitespace byte is not ``{`` or ``[`` are counted and
    discarded without searching for JSON inside them. There is no plain
    JSON fallback or automatic resynchronization.
    """

    HEADER_BYTES = 47
    _WHITESPACE = b" \t\r\n"

    def __init__(
        self,
        *,
        max_body_bytes: int = 64 * 1024,
        max_chunk_bytes: int = 256 * 1024,
        max_frames_per_feed: int = 128,
    ) -> None:
        for value in (max_body_bytes, max_chunk_bytes, max_frames_per_feed):
            if type(value) is not int or value <= 0:
                raise ValueError("Candidate framing limits must be positive integers")
        if max_body_bytes > (1 << 32) - 40:
            raise ValueError("Candidate body limit exceeds the length field")
        self.max_body_bytes = max_body_bytes
        self.max_chunk_bytes = max_chunk_bytes
        self.max_frames_per_feed = max_frames_per_feed
        self.reset()

    def reset(self) -> None:
        """Discard pending bytes and counters for a new known stream boundary."""
        self._buffer = bytearray()
        self._failed = False
        self._opaque_frames = 0

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    @property
    def opaque_frames(self) -> int:
        return self._opaque_frames

    def _fail(self, reason: str) -> None:
        self._buffer.clear()
        self._failed = True
        raise CandidateFramingError(reason)

    def feed(self, chunk: bytes) -> tuple[bytes, ...]:
        """Consume a bounded chunk, retaining only an incomplete envelope.

        All framing errors clear pending data and block further input until
        ``reset()``. Error text never contains source bytes or field values.
        The frame budget includes opaque envelopes and resets on each call;
        the byte budgets bound both pending state and returned bodies.
        """
        if self._failed:
            raise CandidateFramingError("Candidate decoder requires reset")
        if not isinstance(chunk, bytes):
            self._fail("Candidate chunk must be bytes")
        if len(chunk) > self.max_chunk_bytes:
            self._fail("Candidate chunk exceeds the byte limit")
        self._buffer.extend(chunk)
        bodies: list[bytes] = []
        cursor = 0
        frames = 0
        opaque_frames = 0
        while cursor < len(self._buffer):
            available = len(self._buffer) - cursor
            if self._buffer[cursor] < 128:
                self._fail("Invalid candidate envelope header")
            if available < 2:
                break
            if self._buffer[cursor + 1] not in self._WHITESPACE:
                self._fail("Invalid candidate envelope header")
            if available < self.HEADER_BYTES:
                break
            following = int.from_bytes(self._buffer[cursor + 4:cursor + 8], "big")
            body_size = int.from_bytes(self._buffer[cursor + 43:cursor + 47], "big")
            if following != body_size + 39:
                self._fail("Inconsistent candidate envelope lengths")
            if body_size > self.max_body_bytes:
                self._fail("Candidate body exceeds the byte limit")
            end = cursor + self.HEADER_BYTES + body_size
            if len(self._buffer) < end:
                break
            frames += 1
            if frames > self.max_frames_per_feed:
                self._fail("Candidate frame count exceeds the feed limit")
            body = bytes(self._buffer[cursor + self.HEADER_BYTES:end])
            if body.lstrip(self._WHITESPACE).startswith((b"{", b"[")):
                bodies.append(body)
            else:
                opaque_frames += 1
            cursor = end
        if cursor:
            del self._buffer[:cursor]
        self._opaque_frames += opaque_frames
        return tuple(bodies)
