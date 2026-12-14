"""Bounded, value-free diagnostics for archive map-route candidates.

This module compares one complete message only. It establishes no successful
handler, persistent map context, player identity, or import authority.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from .framing import CandidateRoute
from .schema import ShapeLimits, _load, _too_deep
from .verification import CityReference


_ROUTES = {
    (19, 4): "worldmap_enter",
    (19, 5): "worldmap_move",
    (801, 1): "map_enter",
    (801, 2): "map_move",
}
_MAX_ANCHOR = (1 << 31) - 1
_MAX_ID = (1 << 63) - 1


@dataclass(frozen=True, slots=True, repr=False)
class MapDiagnostic:
    """Static labels and counts; no body, reference, context, or identifiers."""

    status: str = "unrelated"
    route_kind: str = "unrelated"
    handler_success: str = field(default="unconfirmed", init=False)
    context_authority: str = field(default="unconfirmed", init=False)
    context_status: str = "unconfirmed"
    error: str | None = None
    truncated: bool = False
    matching_entries: int = 0
    result_check: str = "not_checked"
    map_type_check: str = "not_checked"
    root_map_id_check: str = "not_checked"
    city_level_check: str = "not_checked"
    elem_type_check: str = "not_checked"
    elem_id_check: str = "not_checked"
    player_id_check: str = "not_checked"
    inner_server_check: str = "not_checked"
    root_sid_check: str = "not_checked"


def _strict_integer(value: object, *, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _integer_check(mapping: dict, field: str, *, minimum: int, maximum: int) -> str:
    if field not in mapping:
        return "absent"
    if type(mapping[field]) is not int:
        return "invalid_type"
    if not _strict_integer(mapping[field], minimum=minimum, maximum=maximum):
        return "out_of_range"
    return "positive_integer"


def _comparison(mapping: dict, field: str, expected: int, *, maximum: int) -> str:
    check = _integer_check(mapping, field, minimum=1, maximum=maximum)
    if check != "positive_integer":
        return check
    return "match" if mapping[field] == expected else "mismatch"


def _result_check(mapping: dict) -> str:
    """Classify root.result against the grounded GameLuaCommand.FlyErrorCode predicate.

    E-046 grounded CMP W19, #0 / CSET W0, EQ (int32 result == 0 -> true) and
    TST W22, W19, LSR #31 (flyTxt && result < 0 -> error toast). Lua overrides
    also return false on specific negative codes (-27, -55, -10002, -10003).
    """
    if "result" not in mapping:
        return "absent"
    value = mapping["result"]
    if type(value) is not int:
        return "invalid_type"
    if not -(1 << 31) <= value <= _MAX_ANCHOR:
        return "out_of_range"
    if value == 0:
        return "zero_success"
    return "negative_error" if value < 0 else "positive_nonzero"


def _unclassified_integer(mapping: dict, field: str) -> str:
    if field not in mapping:
        return "absent"
    return "integer_unclassified" if type(mapping[field]) is int else "invalid_type"


def _budget_error(root: dict, limits: ShapeLimits) -> str | None:
    """Bound all containers, without searching them for map records.

    Embedded JSON strings remain strings. No copied traversal frontier can
    exceed the node budget; object/array limits are checked before expansion.
    """
    pending: list[object] = [root]
    visited = 0
    while pending:
        value = pending.pop()
        visited += 1
        if visited > limits.max_nodes:
            return "node_limit"
        if isinstance(value, dict):
            if len(value) > limits.max_object_items:
                return "object_limit"
            children = value.values()
            size = len(value)
        elif isinstance(value, list):
            if len(value) > limits.max_array_items:
                return "array_limit"
            children = value
            size = len(value)
        else:
            continue
        if visited + len(pending) + size > limits.max_nodes:
            return "node_limit"
        pending.extend(children)
    return None


def describe_map_diagnostic(
    route: CandidateRoute, body: bytes, reference: CityReference | None,
    *, limits: ShapeLimits = ShapeLimits(),
) -> MapDiagnostic:
    """Compare direct root.content entries within one candidate frame.

    Name and direct outer X/Y select all matches before level or elemType is
    checked. Any duplicate or incomplete scan prevents selected-entry checks.
    A positive elemId is a diagnostic only; it never replaces playerId. Root
    sid comparison remains separate from the selected entry's serverId.
    """
    if not isinstance(route, CandidateRoute):
        raise ValueError("A candidate route is required")
    if reference is not None and not isinstance(reference, CityReference):
        raise ValueError("Invalid city reference")
    if not isinstance(limits, ShapeLimits):
        raise ValueError("Invalid diagnostic limits")
    kind = _ROUTES.get((route.module_id, route.command_id), "unrelated")
    if kind == "unrelated":
        return MapDiagnostic()
    has_reference = reference is not None and reference.player_name is not None
    reference_check = "not_checked" if has_reference else "no_reference"
    result = MapDiagnostic(
        status="no_reference" if not has_reference else "no_match",
        route_kind=kind,
        context_status="missing_context" if kind.endswith("_move") else "unconfirmed",
        city_level_check=reference_check, elem_type_check=reference_check,
        elem_id_check=reference_check, player_id_check=reference_check,
        inner_server_check=reference_check,
        root_sid_check="no_reference" if reference is None else "not_checked",
    )
    if not isinstance(body, bytes):
        return replace(result, status="invalid_json", error="body_type")
    if len(body) > limits.max_body_bytes:
        return replace(result, status="incomplete", error="body_limit", truncated=True)
    try:
        text = body.decode("utf-8")
    except UnicodeError:
        return replace(result, status="invalid_json", error="invalid_utf8")
    if _too_deep(text, limits.max_depth):
        return replace(result, status="incomplete", error="depth_limit", truncated=True)
    try:
        root = _load(text)
    except (ValueError, RecursionError):
        return replace(result, status="invalid_json", error="invalid_json")
    if not isinstance(root, dict):
        return replace(result, status="invalid_shape", error="root_type")
    budget_error = _budget_error(root, limits)
    if budget_error is not None:
        return replace(result, status="incomplete", error=budget_error, truncated=True)
    map_type = _unclassified_integer(root, "mapType")
    if map_type == "integer_unclassified":
        map_type = "world_map_candidate" if root["mapType"] == 0 else "other_integer"
    result = replace(
        result, result_check=_result_check(root),
        map_type_check=map_type, root_map_id_check=_unclassified_integer(root, "mapId"),
        root_sid_check=("no_reference" if reference is None else
                        _comparison(root, "sid", reference.server_id, maximum=_MAX_ANCHOR)),
    )
    entries = root.get("content")
    if not isinstance(entries, list):
        return replace(result, status="invalid_shape", error="content_type")
    # A name-free reference cannot become a coordinate-only correspondence.
    if not has_reference:
        return result
    matches = 0
    selected = None
    malformed = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("content"), dict):
            malformed = True
            continue
        content = entry["content"]
        if (not _strict_integer(entry.get("x"), minimum=0, maximum=_MAX_ANCHOR)
                or not _strict_integer(entry.get("y"), minimum=0, maximum=_MAX_ANCHOR)
                or ("playerName" in content and not isinstance(content["playerName"], str))):
            malformed = True
            continue
        if (content.get("playerName") == reference.player_name
                and entry["x"] == reference.x and entry["y"] == reference.y):
            matches += 1
            selected = entry
    result = replace(result, matching_entries=matches)
    if malformed:
        return replace(result, status="incomplete", error="entry_type", truncated=True)
    if matches != 1:
        return replace(result, status="no_match" if matches == 0 else "ambiguous_match")
    content = selected["content"]
    elem_type = _unclassified_integer(selected, "elemType")
    if elem_type == "integer_unclassified":
        elem_type = "castle_candidate" if selected["elemType"] == 2 else "other_integer"
    elem_id = _integer_check(selected, "elemId", minimum=1, maximum=_MAX_ID)
    player_id = _integer_check(content, "playerId", minimum=1, maximum=_MAX_ID)
    if player_id == "positive_integer":
        if elem_id != "positive_integer":
            player_id = "elem_id_unavailable"
        else:
            player_id = "match" if content["playerId"] == selected["elemId"] else "mismatch"
    return replace(
        result, status="unique_name_xy",
        city_level_check=_comparison(content, "cityLevel", reference.city_level, maximum=_MAX_ANCHOR),
        elem_type_check=elem_type, elem_id_check=elem_id, player_id_check=player_id,
        inner_server_check=_comparison(content, "serverId", reference.server_id, maximum=_MAX_ANCHOR),
    )
