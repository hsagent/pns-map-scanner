"""Bounded, in-memory JSON schema discovery; no player mapping or I/O.

Only reviewed schema labels are retained. Arbitrary dictionary keys can be
player names or IDs, so unknown labels become ``{*}``, even valid identifiers.
This deliberately loses their spelling; it does not prove an absent field.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, fields
import json
import math


# Vocabulary describes structure, not a contract that any of these are players.
# Unknown subtrees are still traversed, unlike the mini-game shape extractor.
_LABELS = frozenset(
    "content data payload result event code type action update changes add remove "
    "delete list items objects entities map worldMap mapInfo mapData city cityInfo "
    "cities players player user users account accounts info detail details state "
    "snapshot delta full version id elemId elemType playerId userId uid configId name playerName "
    "userName union unionId unionName unionTag codeName alliance allianceId allianceName "
    "allianceTag server serverId region regionId kingdom kingdomId mapType mapId sid cityLevel level "
    "x y pos position coord coords coordinates location shield shieldEnd hasShield "
    "hadFire fire fireEnd timestamp time lastSeen last_seen_utc last_coord_x "
    "last_coord_y shield_end_ms observed_had_fire observed_has_shield player_id "
    "player_name server_id city_level union_id union_name union_tag".split()
)
_EMBEDDED_LABELS = frozenset({"content", "data", "payload", "result"})
_SENSITIVE_TERMS = (
    "token", "password", "passwd", "secret", "cookie", "session",
    "auth", "credential", "email", "phone", "privatekey", "login",
)


@dataclass(frozen=True, slots=True)
class ShapeLimits:
    max_body_bytes: int = 64 * 1024
    max_depth: int = 32
    max_nodes: int = 4096
    max_paths: int = 256
    max_object_items: int = 128
    max_array_items: int = 64
    max_embedded_documents: int = 4
    max_embedded_bytes: int = 64 * 1024

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value <= 0:
                raise ValueError("Schema limits must be positive integers")
        if self.max_depth > 64:
            raise ValueError("Schema depth limit must not exceed 64")


@dataclass(frozen=True, slots=True)
class JsonShape:
    paths: tuple[str, ...] = ()
    truncated: bool = False
    flags: tuple[str, ...] = ()
    error: str | None = None


class _InvalidJson(ValueError):
    pass


def _reject_constant(_value: str):
    raise _InvalidJson()


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise _InvalidJson()
    return number


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidJson()
        result[key] = value
    return result


def _too_deep(text: str, maximum: int) -> bool:
    # Bound decoder recursion before loading. Brackets inside strings are data.
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > maximum:
                return True
        elif char in "]}":
            depth -= 1
    return False


def _load(text: str):
    return json.loads(
        text, parse_constant=_reject_constant, parse_float=_finite_float,
        object_pairs_hook=_unique_object,
    )


def _kind(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _sensitive(key: str) -> bool:
    folded = key.casefold().replace("_", "").replace("-", "")
    return any(term in folded for term in _SENSITIVE_TERMS)


def describe_json_body(body: bytes, *, limits: ShapeLimits = ShapeLimits()) -> JsonShape:
    """Describe one complete UTF-8 object/array; never search inside fragments.

    Errors and flags are static labels. Limits apply across embedded JSON
    containers too. Returned objects contain no input values or raw keys.
    """
    if not isinstance(body, bytes):
        return JsonShape(error="body_type")
    if len(body) > limits.max_body_bytes:
        return JsonShape(truncated=True, error="body_limit")
    try:
        text = body.decode("utf-8")
    except UnicodeError:
        return JsonShape(error="invalid_utf8")
    if _too_deep(text, limits.max_depth):
        return JsonShape(truncated=True, error="depth_limit")
    try:
        root = _load(text)
    except (ValueError, RecursionError):
        return JsonShape(error="invalid_json")
    if not isinstance(root, (dict, list)):
        return JsonShape(error="root_type")

    paths: set[str] = set()
    flags: set[str] = set()
    nodes = embedded_documents = embedded_bytes = 0
    stopped = False

    def add(path: str, kind: str) -> bool:
        nonlocal stopped
        entry = f"{path}:{kind}"
        if entry not in paths and len(paths) >= limits.max_paths:
            flags.add("path_limit")
            stopped = True
            return False
        paths.add(entry)
        return True

    def visit(value, path: str, depth: int, label: str | None = None) -> None:
        nonlocal nodes, stopped, embedded_documents, embedded_bytes
        if stopped:
            return
        if nodes >= limits.max_nodes:
            flags.add("node_limit")
            stopped = True
            return
        nodes += 1
        if not add(path, _kind(value)):
            return
        if isinstance(value, (dict, list)):
            if depth >= limits.max_depth:
                if value:
                    flags.add("depth_limit")
                return
            if isinstance(value, dict):
                if len(value) > limits.max_object_items:
                    flags.add("object_limit")
                # Sort by safe label then raw key only transiently; input order
                # does not change forms when the message fits the budgets.
                def order(key: str):
                    return (0 if key in _LABELS else 1, key)
                for index, key in enumerate(sorted(value, key=order)):
                    if index >= limits.max_object_items or stopped:
                        break
                    if _sensitive(key):
                        add(path + ".{redacted}", "redacted")
                        continue
                    safe = key if key in _LABELS else "{*}"
                    visit(value[key], path + "." + safe, depth + 1, safe)
            else:
                if len(value) > limits.max_array_items:
                    flags.add("array_limit")
                for item in value[:limits.max_array_items]:
                    visit(item, path + "[]", depth + 1)
                    if stopped:
                        break
        elif isinstance(value, str) and label in _EMBEDDED_LABELS:
            if not value.lstrip().startswith(("{", "[")):
                return
            try:
                size = len(value.encode("utf-8"))
            except UnicodeError:
                flags.add("embedded_invalid")
                return
            if (embedded_documents >= limits.max_embedded_documents
                    or embedded_bytes + size > limits.max_embedded_bytes):
                flags.add("embedded_limit")
                return
            embedded_documents += 1
            embedded_bytes += size
            if _too_deep(value, limits.max_depth - depth):
                flags.add("depth_limit")
                return
            try:
                nested = _load(value)
            except (ValueError, RecursionError):
                flags.add("embedded_invalid")
                return
            visit(nested, path + "<json>", depth + 1)

    visit(root, "$", 0)
    truncated = bool(flags & {
        "path_limit", "node_limit", "depth_limit", "object_limit",
        "array_limit", "embedded_limit",
    })
    return JsonShape(tuple(sorted(paths)), truncated, tuple(sorted(flags)))


@dataclass(frozen=True, slots=True)
class ShapeObservation:
    shape: JsonShape
    occurrences: int


class ShapeCatalog:
    """Bounded LRU of descriptions only; no payload, values, or file output."""

    def __init__(self, max_shapes: int = 32, *, limits: ShapeLimits = ShapeLimits()) -> None:
        if type(max_shapes) is not int or not 1 <= max_shapes <= 256:
            raise ValueError("Catalog size must be an integer between 1 and 256")
        self.max_shapes = max_shapes
        self.limits = limits
        self.clear()

    def clear(self) -> None:
        self._shapes: OrderedDict[JsonShape, int] = OrderedDict()
        self.accepted = self.rejected = self.evicted = 0

    def observe(self, body: bytes) -> JsonShape:
        shape = describe_json_body(body, limits=self.limits)
        if shape.error is not None:
            self.rejected += 1
            return shape
        self.accepted += 1
        count = self._shapes.pop(shape, 0) + 1
        self._shapes[shape] = count
        if len(self._shapes) > self.max_shapes:
            self._shapes.popitem(last=False)
            self.evicted += 1
        return shape

    @property
    def observations(self) -> tuple[ShapeObservation, ...]:
        return tuple(ShapeObservation(shape, count) for shape, count in self._shapes.items())
