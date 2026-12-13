"""Opt-in decoder for a candidate server envelope, not a map protocol proof.

The 47-byte envelope was observed in other game messages. Its use for map
messages still needs verification. Feed only ordered, continuous bytes from
one server-to-client stream, starting at an envelope boundary. This module
does not perform TCP reassembly, find boundaries, or recover after gaps.
"""

from __future__ import annotations

from dataclasses import dataclass, field


CANDIDATE_HEADER_BYTES = 47


class CandidateFramingError(ValueError):
    """A static, payload-free framing failure requiring an explicit reset."""


@dataclass(frozen=True, slots=True, repr=False)
class CandidateRoute:
    """Unsigned header fields under an explicitly unconfirmed profile."""

    module_id: int
    command_id: int
    profile: str = field(default="candidate_47_byte", init=False)
    status: str = field(default="unconfirmed", init=False)

    def __post_init__(self) -> None:
        if any(type(value) is not int or not 0 <= value < 1 << 32
               for value in (self.module_id, self.command_id)):
            raise ValueError("Candidate route fields must be unsigned 32-bit integers")


@dataclass(frozen=True, slots=True, repr=False)
class RoutedBody:
    """One transient body paired with its own candidate header route."""

    route: CandidateRoute
    body: bytes


@dataclass(frozen=True, slots=True, repr=False)
class _CandidateHeader:
    body_size: int
    route: CandidateRoute


def parse_candidate_header(
    header: bytes | bytearray, *, max_body_bytes: int,
) -> _CandidateHeader:
    """Validate one full header without retaining it or mutating any state.

    Module at offset 16 and command at offset 20 are candidate unsigned
    big-endian fields, not an assertion about the current map protocol.
    """
    if type(max_body_bytes) is not int or max_body_bytes <= 0:
        raise ValueError("Candidate body limit must be a positive integer")
    if max_body_bytes > (1 << 32) - 40:
        raise ValueError("Candidate body limit exceeds the length field")
    if (not isinstance(header, (bytes, bytearray)) or len(header) != CANDIDATE_HEADER_BYTES
            or header[0] < 128 or header[1] not in b" \t\r\n"):
        raise CandidateFramingError("Invalid candidate envelope header")
    following = int.from_bytes(header[4:8], "big")
    body_size = int.from_bytes(header[43:47], "big")
    if following != body_size + 39:
        raise CandidateFramingError("Inconsistent candidate envelope lengths")
    if body_size > max_body_bytes:
        raise CandidateFramingError("Candidate body exceeds the byte limit")
    route = CandidateRoute(int.from_bytes(header[16:20], "big"),
                           int.from_bytes(header[20:24], "big"))
    return _CandidateHeader(body_size, route)


class CandidateEnvelopeDecoder:
    """Decode an explicitly selected candidate framing on a continuous stream.

    Returned JSON-looking bodies are transient bytes, not parsed records. A
    caller must validate each complete body as one UTF-8 JSON root. Bodies
    whose first non-whitespace byte is not ``{`` or ``[`` are counted and
    discarded without searching for JSON inside them. There is no plain
    JSON fallback or automatic resynchronization.
    """

    HEADER_BYTES = CANDIDATE_HEADER_BYTES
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
        """Compatibility adapter consuming input once and returning bodies."""
        return tuple(item.body for item in self.feed_routed(chunk))

    def feed_routed(self, chunk: bytes) -> tuple[RoutedBody, ...]:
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
        bodies: list[RoutedBody] = []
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
            try:
                header = parse_candidate_header(
                    self._buffer[cursor:cursor + self.HEADER_BYTES],
                    max_body_bytes=self.max_body_bytes,
                )
            except CandidateFramingError as error:
                self._fail(str(error))
            end = cursor + self.HEADER_BYTES + header.body_size
            if len(self._buffer) < end:
                break
            frames += 1
            if frames > self.max_frames_per_feed:
                self._fail("Candidate frame count exceeds the feed limit")
            body = bytes(self._buffer[cursor + self.HEADER_BYTES:end])
            if body.lstrip(self._WHITESPACE).startswith((b"{", b"[")):
                bodies.append(RoutedBody(header.route, body))
            else:
                opaque_frames += 1
            cursor = end
        if cursor:
            del self._buffer[:cursor]
        self._opaque_frames += opaque_frames
        return tuple(bodies)
