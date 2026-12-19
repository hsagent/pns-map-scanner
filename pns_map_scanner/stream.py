"""Exact-flow, bounded TCP reassembly for candidate schema discovery only."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import math
import re

from .connections import GameConnection
from .framing import (
    CandidateEnvelopeDecoder, CandidateFramingError, CandidateRoute,
    decompress_candidate_body, parse_candidate_header,
)
from .map_diagnostics import MapDiagnostic, describe_map_diagnostic
from .map_session import MapSession, MapSessionEvent
from .schema import JsonShape, ShapeCatalog, ShapeLimits, describe_json_body
from .verification import CityReference, CityVerification, CityVerificationSession


MAX_LINE_BYTES = 150_000


@dataclass(frozen=True, slots=True, repr=False)
class PayloadRecord:
    source_ip: str
    source_port: int
    destination_ip: str
    destination_port: int
    sequence: int
    payload: bytes


def parse_payload_line(line: bytes) -> PayloadRecord:
    """Read exactly eight TShark fields; errors never include source data."""
    if not isinstance(line, bytes) or len(line) > MAX_LINE_BYTES:
        raise ValueError("Invalid capture line")
    try:
        fields = line.rstrip(b"\r\n").decode("ascii").split("\t")
        if len(fields) != 8:
            raise ValueError()
        frame, timestamp, src, dst, sport, dport, seq, payload_hex = fields
        if not frame.isdecimal() or int(frame) <= 0 or not math.isfinite(float(timestamp)):
            raise ValueError()
        if not all(value.isdecimal() for value in (sport, dport, seq)):
            raise ValueError()
        source_port, destination_port, sequence = int(sport), int(dport), int(seq)
        if not (1 <= source_port <= 65535 and 1 <= destination_port <= 65535
                and 0 <= sequence < 1 << 32):
            raise ValueError()
        source_ip, destination_ip = str(ipaddress.IPv4Address(src)), str(ipaddress.IPv4Address(dst))
        if (len(payload_hex) > 131070 or len(payload_hex) % 2
                or (payload_hex and re.fullmatch(r"[0-9A-Fa-f]+", payload_hex) is None)):
            raise ValueError()
        payload = bytes.fromhex(payload_hex)
    except (ValueError, UnicodeError):
        raise ValueError("Invalid capture line") from None
    return PayloadRecord(source_ip, source_port, destination_ip, destination_port, sequence, payload)


class DiscoveryStreamError(ValueError):
    """Static, payload-free error. Discard the stream after a failure."""


@dataclass(frozen=True, slots=True, repr=False)
class DiscoveryEvent:
    """One frame's diagnostics, without retaining its body or header."""

    route: CandidateRoute
    shape: JsonShape
    verification: CityVerification | None
    map_diagnostic: MapDiagnostic | None = None


class DiscoveryStream:
    """Reassemble one exact flow, then describe candidate envelope bodies.

    The initial capture may start inside a frame. Before synchronization only,
    up to max_prefix_bytes may be skipped to a redundant-length binary header
    followed by a complete valid object/array root. Never search for plain JSON.
    After synchronization a gap is retained, not skipped. Conflicting overlap
    in pending bytes or the most recent envelope-sized history fails closed;
    older fully consumed retransmissions are ignored. There is no recovery
    across missing TCP bytes. Transient history is cleared by close().
    """

    def __init__(
        self, connection: GameConnection, *, max_pending_bytes: int = 256 * 1024,
        max_segments: int = 128, max_prefix_bytes: int = 4096,
        reference: CityReference | None = None,
        limits: ShapeLimits = ShapeLimits(),
        map_session: MapSession | None = None,
    ) -> None:
        for limit in (max_pending_bytes, max_segments, max_prefix_bytes):
            if type(limit) is not int or limit <= 0:
                raise ValueError("Stream limits must be positive integers")
        if not isinstance(limits, ShapeLimits):
            raise ValueError("Invalid schema limits")
        if map_session is not None and not isinstance(map_session, MapSession):
            raise ValueError("Invalid map session")
        self._connection = connection
        self._closed = False
        if reference is not None and not isinstance(reference, CityReference):
            raise ValueError("Invalid city reference")
        self._limits = limits
        self._reference_city = reference
        self._map_session = map_session
        self._map_events: tuple[MapSessionEvent, ...] = ()
        self._verification_session = (
            CityVerificationSession(reference) if reference is not None else None
        )
        self._events: tuple[DiscoveryEvent, ...] = ()
        self.max_pending_bytes = max_pending_bytes
        self.max_segments = max_segments
        self.max_prefix_bytes = max_prefix_bytes
        self.catalog = ShapeCatalog(limits=limits)
        self._decoder = CandidateEnvelopeDecoder(
            max_body_bytes=max(64 * 1024, limits.max_body_bytes),
            max_chunk_bytes=max(256 * 1024, max_pending_bytes),
            max_decompressed_bytes=max(512 * 1024, limits.max_body_bytes),
        )
        self._history = b""
        self._history_start = 0
        self._history_limit = self._decoder.max_body_bytes + self._decoder.HEADER_BYTES
        self._segments: list[tuple[int, bytes]] = []
        self._reference: int | None = None
        self._next: int | None = None
        self.failed = False
        self.records = self.payload_bytes = self.skipped_prefix_bytes = 0
        self.frames = 0
        self.opaque_frames = self.compressed_frames = self.decompressed_frames = 0

    @property
    def connection(self) -> GameConnection:
        return self._connection

    @property
    def synchronized(self) -> bool:
        return self._next is not None

    @property
    def pending_bytes(self) -> int:
        return sum(len(data) for _, data in self._segments) + self._decoder.pending_bytes

    @property
    def verifications(self) -> tuple[CityVerification, ...]:
        """Compatibility view of the most recent call's atomic events."""
        return tuple(event.verification for event in self._events
                     if event.verification is not None)

    @property
    def map_events(self) -> tuple[MapSessionEvent, ...]:
        """Worldmap session events produced by the most recent add_line_events call."""
        return self._map_events

    def close(self) -> None:
        """Stop this stream and drop private state; retain the shape catalog."""
        self._closed = True
        self._segments.clear()
        self._decoder.reset()
        self._history = b""
        if self._verification_session is not None:
            self._verification_session.close()
            self._verification_session = None
        if self._map_session is not None:
            self._map_session.reset()
        self._map_events = ()
        self._reference_city = None
        self._events = ()

    def _fail(self, reason: str) -> None:
        self.close()
        self.failed = True
        raise DiscoveryStreamError(reason)

    def _insert(self, sequence: int, data: bytes) -> None:
        merged: list[tuple[int, bytes]] = []
        for start, payload in sorted([*self._segments, (sequence, data)], key=lambda item: item[0]):
            if not merged or start > merged[-1][0] + len(merged[-1][1]):
                merged.append((start, payload))
                continue
            previous_start, previous = merged[-1]
            offset = start - previous_start
            overlap = min(len(payload), len(previous) - offset)
            if previous[offset:offset + overlap] != payload[:overlap]:
                self._fail("Conflicting TCP overlap")
            if len(payload) > overlap:
                merged[-1] = (previous_start, previous + payload[overlap:])
        self._segments = merged
        if len(merged) > self.max_segments or self.pending_bytes > self.max_pending_bytes:
            self._fail("TCP buffering limit reached")

    def _initial_boundary(self, data: bytes) -> int | None:
        # Binary header candidate, not a scan for punctuation in arbitrary bytes.
        search_end = min(len(data), self.max_prefix_bytes + 1)
        offset = 0
        while offset < search_end:
            if (data[offset] < 128 or len(data) < offset + self._decoder.HEADER_BYTES
                    or data[offset + 1] not in b" \t\r\n"):
                offset += 1
                continue
            try:
                header = parse_candidate_header(
                    data[offset:offset + self._decoder.HEADER_BYTES],
                    max_body_bytes=self._decoder.max_body_bytes,
                )
            except CandidateFramingError:
                offset += 1
                continue
            end = offset + self._decoder.HEADER_BYTES + header.body_size
            if len(data) < end:
                # Do not promote a later nested header out of this partial body.
                return None
            raw_body = data[offset + self._decoder.HEADER_BYTES:end]
            candidate_body = (
                decompress_candidate_body(
                    raw_body, max_decompressed_bytes=self._decoder.max_decompressed_bytes,
                )
                if header.compressed else raw_body
            )
            if candidate_body is not None and describe_json_body(
                candidate_body, limits=self._limits,
            ).error is None:
                return offset
            # A whole opaque envelope is not a search region for nested frames.
            offset = end
        return None

    def add_line(self, line: bytes) -> tuple[JsonShape, ...]:
        """Compatibility adapter consuming the line once and returning shapes."""
        return tuple(event.shape for event in self.add_line_events(line))

    def add_line_events(self, line: bytes) -> tuple[DiscoveryEvent, ...]:
        """Consume one line and pair each shape/check with its own route.

        Candidate route fields are diagnostics only. Verification retains its
        existing strict checks and single connection-wide identity baseline.
        """
        self._events = ()
        self._map_events = ()
        if self.failed:
            raise DiscoveryStreamError("Discovery stream requires restart")
        if self._closed:
            raise DiscoveryStreamError("Discovery stream is closed")
        try:
            record = parse_payload_line(line)
        except ValueError:
            self._fail("Invalid capture line")
        connection = self.connection
        actual = (record.source_ip, record.source_port, record.destination_ip, record.destination_port)
        expected = (connection.remote_ip, connection.remote_port, connection.local_ip, connection.local_port)
        if actual != expected:
            self._fail("Capture is outside the selected connection")
        if not record.payload:
            return ()
        self.records += 1
        self.payload_bytes += len(record.payload)
        reference = self._next if self._next is not None else self._reference
        if reference is None:
            sequence = record.sequence
            self._reference = sequence
        else:
            delta = ((record.sequence - (reference & 0xFFFFFFFF) + (1 << 31)) % (1 << 32)) - (1 << 31)
            sequence = reference + delta
        data = record.payload
        if self._next is not None:
            overlap_start = max(sequence, self._history_start)
            overlap_end = min(sequence + len(data), self._next)
            if overlap_start < overlap_end:
                known = self._history[overlap_start - self._history_start:overlap_end - self._history_start]
                observed = data[overlap_start - sequence:overlap_end - sequence]
                if known != observed:
                    self._fail("Conflicting TCP overlap")
            if sequence + len(data) <= self._next:
                return ()
            if sequence < self._next:
                data = data[self._next - sequence:]
                sequence = self._next
        self._insert(sequence, data)
        if self._next is None:
            start, joined = self._segments[0]
            boundary = self._initial_boundary(joined)
            if boundary is None:
                if len(joined) > self.max_prefix_bytes + 47 + self._decoder.max_body_bytes:
                    self._fail("Candidate envelope boundary not found")
                return ()
            self.skipped_prefix_bytes = boundary
            self._next = start + boundary
            self._segments[0] = (self._next, joined[boundary:])
        events: list[DiscoveryEvent] = []
        map_events: list[MapSessionEvent] = []
        while self._segments and self._segments[0][0] == self._next:
            start, joined = self._segments.pop(0)
            try:
                bodies = self._decoder.feed_routed(joined)
            except CandidateFramingError:
                self._fail("Candidate envelope framing failed")
            self._next = start + len(joined)
            self._history = (self._history + joined)[-self._history_limit:]
            self._history_start = self._next - len(self._history)
            self.frames += len(bodies)
            self.opaque_frames = self._decoder.opaque_frames
            self.compressed_frames = self._decoder.compressed_frames
            self.decompressed_frames = self._decoder.decompressed_frames
            for routed in bodies:
                shape = self.catalog.observe(routed.body)
                verification = (self._verification_session.verify(routed.body)
                                if self._verification_session is not None else None)
                diagnostic = describe_map_diagnostic(
                    routed.route, routed.body, self._reference_city, limits=self._limits,
                )
                if self._map_session is not None:
                    map_event = self._map_session.observe_frame(routed.route, routed.body)
                    if map_event.action != "unrelated":
                        map_events.append(map_event)
                events.append(DiscoveryEvent(
                    routed.route, shape, verification,
                    diagnostic if diagnostic.route_kind != "unrelated" else None,
                ))
        self._events = tuple(events)
        self._map_events = tuple(map_events)
        return self._events
