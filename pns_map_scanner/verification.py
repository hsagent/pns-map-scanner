"""Transient comparison of one user-supplied city with one complete message.

This is verification, not a player importer. No arbitrary recursive lookup,
ID fallback, time conversion, logging, or file/network I/O is performed.
Returned summaries contain static labels and counts only.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from typing import BinaryIO

from .schema import ShapeLimits, _load, _too_deep


_IDENTITY_FIELDS = ("id", "playerId", "userId", "uid", "serverId", "regionId", "kingdomId")
_OUTER_ELEMENT_FIELDS = ("elemId", "elemType")
_MAP_CONTEXT_FIELDS = ("mapType", "mapId", "sid")


def _integer(value: object, *, minimum: int = 0, maximum: int = (1 << 31) - 1) -> bool:
    return type(value) is int and minimum <= value <= maximum


@dataclass(frozen=True, slots=True, repr=False)
class CityReference:
    server_id: int
    x: int
    y: int
    city_level: int
    player_name: str | None = None

    def __post_init__(self) -> None:
        if (not _integer(self.server_id, minimum=1)
                or not _integer(self.x) or not _integer(self.y)
                or not _integer(self.city_level, minimum=1)):
            raise ValueError("Invalid city reference")
        name = self.player_name
        if name is not None and (not isinstance(name, str) or not name.strip()
                                 or len(name) > 256 or not name.isprintable()):
            raise ValueError("Invalid city reference")


def read_city_reference(source: BinaryIO) -> CityReference:
    """Read one bounded private stdin line, never a file or CLI value."""
    body = source.readline(4097)
    if not isinstance(body, bytes) or len(body) > 4096:
        raise ValueError("Invalid city reference")
    try:
        text = body.decode("utf-8")
        if _too_deep(text, 4):
            raise ValueError()
        value = _load(text)
        required = {"server_id", "x", "y", "city_level"}
        if (not isinstance(value, dict) or not required <= value.keys()
                or not value.keys() <= required | {"player_name"}):
            raise ValueError()
        return CityReference(**value)
    except (TypeError, ValueError, UnicodeError, RecursionError):
        raise ValueError("Invalid city reference") from None


@dataclass(frozen=True, slots=True)
class CityAnchorDiagnostic:
    comparisons: tuple[str, ...]
    count: int


@dataclass(frozen=True, slots=True)
class CityCorrespondence:
    """Exact name, outer XY and level within one body; never an import ID.

    The region is compared separately and may be absent or contradictory.
    A unique correspondence is local to this body, not a verified player.
    """

    status: str = "unavailable"
    matching_entries: int = 0
    region_check: str = "unconfirmed"
    entity_profile: tuple[str, ...] = ()
    identity_profile: tuple[str, ...] = ()
    outer_element_profile: tuple[str, ...] = ()
    map_context_profile: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CityIdObservation:
    """Session-local equality in distinct bodies, without identifiers."""

    status: str = "not_requested"
    observations: int = 0
    reason: str = "not_requested"
    region_context: str = "unconfirmed"


@dataclass(frozen=True, slots=True)
class FlatSiblingCorrespondence:
    """Weaker direct-array name/XY diagnostic, never a city or import ID.

    Fields belong to one flat sibling entry. Unknown container labels and
    source values are never returned, and this result cannot supply a region
    or identifier to city verification or the private ID session.
    """

    status: str = "unavailable"
    matching_entries: int = 0
    city_level_check: str = "unconfirmed"
    identity_profile: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CityVerification:
    status: str
    error: str | None = None
    truncated: bool = False
    candidates: int = 0
    matching_entries: int = 0
    checks: tuple[str, ...] = ()
    entity_profile: tuple[str, ...] = ()
    anchor_diagnostics: tuple[CityAnchorDiagnostic, ...] = ()
    correspondence: CityCorrespondence = CityCorrespondence()
    id_observation: CityIdObservation = CityIdObservation()
    flat_correspondence: FlatSiblingCorrespondence = FlatSiblingCorrespondence()


def _kind(value: object) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _footprint(value: object) -> bool:
    return (isinstance(value, list) and 1 <= len(value) <= 16
            and all(isinstance(item, dict) and _integer(item.get("x"))
                    and _integer(item.get("y")) for item in value))


def _compare_integer(mapping: dict, field: str, expected: int, *, minimum: int = 0) -> str:
    if field not in mapping:
        return "absent"
    value = mapping[field]
    if type(value) is not int:
        return "invalid_type"
    if not _integer(value, minimum=minimum):
        return "out_of_range"
    return "match" if value == expected else "mismatch"


def _anchor_comparisons(entry: dict, content: dict, reference: CityReference) -> tuple[str, ...]:
    comparisons = [
        "outer_x:" + _compare_integer(entry, "x", reference.x),
        "outer_y:" + _compare_integer(entry, "y", reference.y),
        "server_id:" + _compare_integer(content, "serverId", reference.server_id, minimum=1),
        "city_level:" + _compare_integer(content, "cityLevel", reference.city_level, minimum=1),
    ]
    if reference.player_name is None:
        name = "not_requested"
    elif "playerName" not in content:
        name = "absent"
    elif not isinstance(content["playerName"], str):
        name = "invalid_type"
    else:
        name = "match" if content["playerName"] == reference.player_name else "mismatch"
    comparisons.append("player_name:" + name)
    if "coords" not in content:
        footprint = "absent"
    elif not _footprint(content["coords"]):
        footprint = "invalid"
    elif any(item["x"] == reference.x and item["y"] == reference.y for item in content["coords"]):
        footprint = "contains"
    else:
        footprint = "outside"
    comparisons.append("footprint_reference:" + footprint)
    return tuple(comparisons)


def _entity_profile(content: dict) -> tuple[str, ...]:
    profile = []
    for field in ("playerId", "id", "unionId", "shieldEnd", "hasShield", "hadFire", "coords"):
        if field not in content:
            kind = "absent"
        elif field == "playerId" and _integer(content[field], minimum=1, maximum=(1 << 63) - 1):
            kind = "positive_integer"
        elif field == "coords" and _footprint(content[field]):
            kind = "xy_array"
        else:
            kind = _kind(content[field])
        profile.append(f"{field}:{kind}")
    return tuple(profile)


def _identity_profile(entry: dict, content: dict) -> tuple[str, ...]:
    """Reviewed field types in each layer; never an identifier fallback."""
    return tuple(
        f"{layer}.{field}:{_kind(mapping[field]) if field in mapping else 'absent'}"
        for layer, mapping in (("outer", entry), ("inner", content))
        for field in _IDENTITY_FIELDS
    )


def _outer_element_profile(entry: dict) -> tuple[str, ...]:
    """Outer map-element types only; elemId is never a player-ID fallback."""
    return tuple(f"outer.{field}:{_kind(entry[field]) if field in entry else 'absent'}"
                 for field in _OUTER_ELEMENT_FIELDS)


def _map_context_profile(root: dict) -> tuple[str, ...]:
    """Root map-context types only; no root value supplies city region."""
    return tuple(f"root.{field}:{_kind(root[field]) if field in root else 'absent'}"
                 for field in _MAP_CONTEXT_FIELDS)


def _flat_sibling_correspondence(root: dict, reference: CityReference,
                                 limits: ShapeLimits) -> FlatSiblingCorrespondence:
    """Inspect direct root arrays within shared budgets, without recursion.

    All matching name/XY entries count before checking the optional level.
    Budgets are checked before inspecting entries so key/array order cannot
    turn an incomplete scan into a unique result or change a partial count.
    """
    if reference.player_name is None:
        return FlatSiblingCorrespondence("not_requested")
    if len(root) > limits.max_object_items:
        return FlatSiblingCorrespondence("incomplete")
    arrays = tuple(value for key, value in root.items()
                   if key != "content" and isinstance(value, list))
    if (any(len(array) > limits.max_array_items for array in arrays)
            or sum(map(len, arrays)) > limits.max_nodes):
        return FlatSiblingCorrespondence("incomplete")
    matches = 0
    selected = None
    for array in arrays:
        for entry in array:
            if (not isinstance(entry, dict)
                    or not isinstance(entry.get("playerName"), str)
                    or entry["playerName"] != reference.player_name
                    or not _integer(entry.get("x")) or entry["x"] != reference.x
                    or not _integer(entry.get("y")) or entry["y"] != reference.y):
                continue
            matches += 1
            selected = entry
    if matches != 1:
        return FlatSiblingCorrespondence("no_match" if matches == 0 else "ambiguous_match", matches)
    level = _compare_integer(selected, "cityLevel", reference.city_level, minimum=1)
    if level not in ("absent", "match"):
        return FlatSiblingCorrespondence("level_conflict", matches, level)
    profile = tuple(f"{field}:{_kind(selected[field]) if field in selected else 'absent'}"
                    for field in _IDENTITY_FIELDS)
    return FlatSiblingCorrespondence("unique_name_xy", matches, level, profile)


def _correspondence(reference: CityReference, matches: int, selected: dict | None,
                    selected_entry: dict | None, truncated: bool, root: dict) -> CityCorrespondence:
    if reference.player_name is None:
        return CityCorrespondence("not_requested")
    if truncated:
        return CityCorrespondence("incomplete", matches)
    if matches != 1:
        return CityCorrespondence("no_match" if matches == 0 else "ambiguous_match", matches)
    return CityCorrespondence(
        "unique_name_xy_level", matches,
        _compare_integer(selected, "serverId", reference.server_id, minimum=1),
        _entity_profile(selected),
        _identity_profile(selected_entry, selected),
        _outer_element_profile(selected_entry),
        _map_context_profile(root),
    )


def verify_city_body(body: bytes, reference: CityReference) -> CityVerification:
    """Compare anchors within one root.content entry; never combine entries.

    Coordinates are compared directly, without guessed offsets or swapping.
    The optional exact name is not case-folded or normalized. Duplicate matches
    remain ambiguous. Any skipped malformed entry or item limit prevents a
    unique-match claim. A match says nothing about shield units or ID stability.
    The separate name/XY/level correspondence never supplies a missing region
    or changes the strict result; its profiles contain types, not values.
    Outer element and root map-context types are separate diagnostics and
    never replace the selected content's playerId or serverId.
    The weaker direct sibling-array diagnostic is independent of both city
    results and never supplies identifiers to their private ID session.
    """
    return _verify_city_body(body, reference)[0]


def _verify_city_body(body: bytes, reference: CityReference) -> tuple[CityVerification, dict | None]:
    # The selected entry is transient and private to this module. Public callers
    # receive only CityVerification; the session reuses this same bounded parse.
    if not isinstance(reference, CityReference):
        raise ValueError("A city reference is required")
    limits = ShapeLimits()
    if not isinstance(body, bytes):
        return CityVerification("invalid_json", error="body_type"), None
    if len(body) > limits.max_body_bytes:
        return CityVerification("invalid_json", error="body_limit", truncated=True), None
    try:
        text = body.decode("utf-8")
    except UnicodeError:
        return CityVerification("invalid_json", error="invalid_utf8"), None
    if _too_deep(text, limits.max_depth):
        return CityVerification("invalid_json", error="depth_limit", truncated=True), None
    try:
        root = _load(text)
    except (ValueError, RecursionError):
        return CityVerification("invalid_json", error="invalid_json"), None
    if not isinstance(root, dict):
        return CityVerification("invalid_shape", error="root_type"), None
    flat = _flat_sibling_correspondence(root, reference, limits)
    verification, selected = _verify_city_entries(root, reference, limits)
    return replace(verification, flat_correspondence=flat), selected


def _verify_city_entries(root: dict, reference: CityReference,
                         limits: ShapeLimits) -> tuple[CityVerification, dict | None]:
    """Retain the strict root.content contract independently of siblings."""
    entries = root.get("content")
    if not isinstance(entries, list):
        return CityVerification("invalid_shape", error="content_type"), None

    truncated = len(entries) > limits.max_array_items
    error = "entry_limit" if truncated else None
    candidates = matches = 0
    selected = None
    named_matches = 0
    named_selected = None
    named_entry = None
    diagnostic_counts: dict[tuple[str, ...], int] = {}
    for entry in entries[:limits.max_array_items]:
        if not isinstance(entry, dict) or not isinstance(entry.get("content"), dict):
            truncated = True
            error = error or "entry_type"
            continue
        content = entry["content"]
        if "playerName" not in content and "cityLevel" not in content:
            continue
        candidates += 1
        comparisons = _anchor_comparisons(entry, content, reference)
        diagnostic_counts[comparisons] = diagnostic_counts.get(comparisons, 0) + 1
        xy_level_match = (
            _integer(entry.get("x")) and entry["x"] == reference.x
            and _integer(entry.get("y")) and entry["y"] == reference.y
            and _integer(content.get("cityLevel"), minimum=1)
            and content["cityLevel"] == reference.city_level
        )
        name_match = reference.player_name is None or (
            isinstance(content.get("playerName"), str)
            and content["playerName"] == reference.player_name
        )
        if xy_level_match and name_match and reference.player_name is not None:
            named_matches += 1
            named_selected = content
            named_entry = entry
        if (not xy_level_match or not name_match
                or not _integer(content.get("serverId"), minimum=1)
                or content["serverId"] != reference.server_id):
            continue
        matches += 1
        selected = content

    diagnostics = tuple(CityAnchorDiagnostic(comparisons, count)
                        for comparisons, count in sorted(diagnostic_counts.items()))
    correspondence = _correspondence(reference, named_matches, named_selected, named_entry, truncated, root)
    if truncated:
        return CityVerification("incomplete", error, True, candidates, matches,
                                anchor_diagnostics=diagnostics, correspondence=correspondence), None
    if matches != 1:
        return CityVerification("no_match" if matches == 0 else "ambiguous_match",
                                candidates=candidates, matching_entries=matches,
                                anchor_diagnostics=diagnostics, correspondence=correspondence), (
                                    named_selected if named_matches == 1 else None)

    checks = ["outer_x_match", "outer_y_match", "server_id_match", "city_level_match"]
    if reference.player_name is not None:
        checks.append("player_name_match")
    coords = selected.get("coords")
    if "coords" not in selected:
        checks.append("footprint_absent")
    elif not _footprint(coords):
        checks.append("footprint_invalid")
    else:
        contains = any(item["x"] == reference.x and item["y"] == reference.y for item in coords)
        checks.append("outer_within_footprint" if contains else "outer_outside_footprint")
    return CityVerification("unique_match", candidates=candidates, matching_entries=1,
                            checks=tuple(checks), entity_profile=_entity_profile(selected),
                            anchor_diagnostics=diagnostics, correspondence=correspondence), (
                                named_selected if named_matches == 1 else None)


class CityVerificationSession:
    """Bounded private ID comparison for one reference and incoming flow.

    Equal IDs in byte-distinct bodies do not prove independent snapshots,
    player identity, a missing region, or permission to merge database rows.
    Digests and the baseline ID stay private in RAM, without history eviction.
    A new reference or flow requires a new session; close is terminal.
    """

    __slots__ = ("_reference", "_player_id", "_digests", "_summary", "_closed")
    MAX_OBSERVATIONS = 64

    def __init__(self, reference: CityReference) -> None:
        if not isinstance(reference, CityReference):
            raise ValueError("A city reference is required")
        self._reference = reference
        self._player_id: int | None = None
        self._digests: set[bytes] = set()
        self._summary = CityIdObservation(
            "not_observed", reason="not_observed") if reference.player_name is not None else CityIdObservation()
        self._closed = False

    @property
    def summary(self) -> CityIdObservation:
        return self._summary

    def _clear_private(self) -> None:
        self._player_id = None
        self._digests.clear()

    def close(self) -> None:
        self._clear_private()
        self._reference = None
        self._closed = True
        self._summary = CityIdObservation("closed", reason="closed")

    def _invalidate(self, reason: str) -> CityIdObservation:
        self._clear_private()
        self._summary = replace(self._summary, status="invalidated", reason=reason)
        return self._summary

    def verify(self, body: bytes) -> CityVerification:
        if self._closed:
            raise ValueError("Verification session is closed")
        verification, selected = _verify_city_body(body, self._reference)
        observation = self._observe(body, verification, selected)
        return replace(verification, id_observation=observation)

    def _observe(self, body: bytes, verification: CityVerification,
                 selected: dict | None) -> CityIdObservation:
        if self._reference.player_name is None or self._summary.status == "invalidated":
            return self._summary
        if verification.status == "invalid_json":
            return self._invalidate("invalid_json")
        if verification.truncated:
            if self._summary.observations == 0 and self._summary.status == "not_observed":
                return replace(self._summary, reason="waiting_for_complete_body")
            return self._invalidate("incomplete_body")
        correspondence = verification.correspondence
        if correspondence.status == "ambiguous_match":
            return self._invalidate("ambiguous_correspondence")
        if correspondence.status != "unique_name_xy_level":
            return replace(self._summary, reason="not_observed")
        if correspondence.region_check not in ("match", "absent"):
            return self._invalidate("region_conflict")
        player_id = selected.get("playerId") if selected is not None else None
        if not _integer(player_id, minimum=1, maximum=(1 << 63) - 1):
            return self._invalidate("invalid_player_id")
        if self._summary.status == "changed":
            return self._summary
        digest = sha256(body).digest()
        if digest in self._digests:
            return replace(self._summary, reason="duplicate_body")
        if len(self._digests) >= self.MAX_OBSERVATIONS:
            return self._invalidate("observation_limit")
        self._digests.add(digest)
        count = self._summary.observations + 1
        region = ("matched" if correspondence.region_check == "match"
                  and (count == 1 or self._summary.region_context == "matched")
                  else "unconfirmed")
        if count == 1:
            self._player_id = player_id
            status, reason = "insufficient", "first_observation"
        elif player_id == self._player_id:
            status, reason = "unchanged", "equal_player_id"
        else:
            status, reason = "changed", "different_player_id"
            self._clear_private()
        self._summary = CityIdObservation(status, count, reason, region)
        return self._summary
