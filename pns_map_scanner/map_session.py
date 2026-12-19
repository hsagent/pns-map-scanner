"""Stateful worldmap session parser for passive castle ingestion.

Tracks the grounded Worldmap lifecycle (E-014, E-015, E-046, E-048, E-049):
- 19/4 (ENTER_ASSIGN_MAP): result == 0, mapType == 0, positive integer root.sid
  opens the active region context and extracts elemType == 2 castle entries.
  Any non-zero result, non-world mapType, missing/invalid sid, or malformed
  body clears the active context fail-closed.
- 19/5 (MOVE_ASSIGN): result == 0 while a context is active extracts
  elemType == 2 castle entries bound to the active server_id. Without an active
  19/4 context, 19/5 is ignored and never guesses a region. result == -10002
  (client city-scene fallback) clears the active context.
- 19/6 (LEFT_ASSIGN_MAP): result == 0 closes the active context.
- Stream reset / close / TCP failure: reset() clears the active context.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .framing import CandidateRoute
from .map_diagnostics import _budget_error
from .models import Player
from .schema import ShapeLimits, _load, _too_deep
from .shield import parse_wire_shield_end_ms


WORLDMAP_MODULE_ID = 19
CMD_ENTER_ASSIGN_MAP = 4
CMD_MOVE_ASSIGN = 5
CMD_LEFT_ASSIGN_MAP = 6
MAP_TYPE_WORLD_MAP = 0
ELEM_TYPE_CASTLE = 2
RESULT_KICK_TO_CITY = -10002
LIVE_WORLDMAP_SOURCE = "live:worldmap"

_MAX_INT32 = (1 << 31) - 1
_MIN_INT32 = -(1 << 31)
_MAX_INT64 = (1 << 63) - 1

DEFAULT_MAP_SESSION_LIMITS = ShapeLimits(
    max_body_bytes=512 * 1024,
    max_nodes=32768,
    max_array_items=512,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _strict_int(value: object, *, minimum: int, maximum: int) -> int | None:
    if type(value) is int and minimum <= value <= maximum:
        return value
    return None


@dataclass(frozen=True, slots=True)
class MapSessionContext:
    """Active worldmap region context established by a valid 19/4 frame."""

    server_id: int
    map_type: int
    map_id: int | None = None


@dataclass(frozen=True, slots=True, repr=False)
class MapSessionEvent:
    """Outcome of feeding one routed frame into MapSession."""

    action: str
    context: MapSessionContext | None = None
    players: tuple[Player, ...] = ()
    non_castle_entries: int = 0
    malformed_entries: int = 0
    error: str | None = None


def _extract_castle(
    entry: object, *, server_id: int, observed_utc: str,
) -> tuple[Player | None, str]:
    """Validate and convert one worldmap DTO entry into a Player.

    Returns ``(player, status)`` where status is ``"castle"``, ``"non_castle"``,
    or ``"malformed"``.
    """
    if not isinstance(entry, dict):
        return None, "malformed"
    elem_type = _strict_int(entry.get("elemType"), minimum=0, maximum=_MAX_INT32)
    if elem_type is None:
        return None, "malformed"
    if elem_type != ELEM_TYPE_CASTLE:
        return None, "non_castle"
    elem_id = _strict_int(entry.get("elemId"), minimum=1, maximum=_MAX_INT64)
    x = _strict_int(entry.get("x"), minimum=0, maximum=_MAX_INT32)
    y = _strict_int(entry.get("y"), minimum=0, maximum=_MAX_INT32)
    content = entry.get("content")
    if elem_id is None or x is None or y is None or not isinstance(content, dict):
        return None, "malformed"
    player_name = content.get("playerName")
    if not isinstance(player_name, str) or not player_name.strip():
        return None, "malformed"

    city_level = _strict_int(content.get("cityLevel"), minimum=0, maximum=_MAX_INT32)
    raw_union_id = _strict_int(content.get("unionId"), minimum=0, maximum=_MAX_INT64)
    if raw_union_id == 0:
        union_id = "0"
        union_name = None
        union_tag = None
    else:
        union_id = str(raw_union_id) if raw_union_id is not None else None
        raw_union_name = content.get("unionName")
        union_name = (
            raw_union_name
            if isinstance(raw_union_name, str) and raw_union_name
            else None
        )
        raw_code_name = content.get("codeName")
        raw_union_tag = (
            raw_code_name
            if isinstance(raw_code_name, str) and raw_code_name
            else content.get("unionTag")
        )
        union_tag = (
            raw_union_tag
            if isinstance(raw_union_tag, str) and raw_union_tag
            else None
        )
    shield_end_ms = parse_wire_shield_end_ms(content.get("shieldEnd"))
    has_shield = content.get("hasShield")
    observed_has_shield = has_shield if type(has_shield) is bool else None
    had_fire = content.get("hadFire")
    observed_had_fire = had_fire if type(had_fire) is bool else None

    player = Player(
        player_name=player_name,
        player_id=str(elem_id),
        union_id=union_id,
        union_name=union_name,
        union_tag=union_tag,
        server_id=server_id,
        city_level=city_level,
        x=x,
        y=y,
        shield_end_ms=shield_end_ms,
        observed_has_shield=observed_has_shield,
        observed_had_fire=observed_had_fire,
        last_seen_utc=observed_utc,
        source=LIVE_WORLDMAP_SOURCE,
    )
    return player, "castle"


class MapSession:
    """Fail-closed state machine for passive worldmap castle ingestion."""

    def __init__(self, *, limits: ShapeLimits = DEFAULT_MAP_SESSION_LIMITS) -> None:
        if not isinstance(limits, ShapeLimits):
            raise ValueError("Invalid map session limits")
        self._limits = limits
        self._context: MapSessionContext | None = None

    @property
    def active_context(self) -> MapSessionContext | None:
        return self._context

    def reset(self) -> None:
        """Clear active worldmap context on stream close, reset, or failure."""
        self._context = None

    def _decode_root(self, body: bytes) -> tuple[dict | None, str | None]:
        if not isinstance(body, bytes):
            return None, "body_type"
        if len(body) > self._limits.max_body_bytes:
            return None, "body_limit"
        try:
            text = body.decode("utf-8")
        except UnicodeError:
            return None, "invalid_utf8"
        if _too_deep(text, self._limits.max_depth):
            return None, "depth_limit"
        try:
            root = _load(text)
        except (ValueError, RecursionError):
            return None, "invalid_json"
        if not isinstance(root, dict):
            return None, "root_type"
        budget_error = _budget_error(root, self._limits)
        if budget_error is not None:
            return None, budget_error
        return root, None

    @staticmethod
    def _extract_entries(
        entries: object, *, server_id: int, observed_utc: str,
    ) -> tuple[tuple[Player, ...], int, int, str | None]:
        if entries is None:
            return (), 0, 0, None
        if not isinstance(entries, list):
            return (), 0, 0, "content_type"
        players: list[Player] = []
        non_castle = 0
        malformed = 0
        for entry in entries:
            player, status = _extract_castle(
                entry, server_id=server_id, observed_utc=observed_utc,
            )
            if status == "castle" and player is not None:
                players.append(player)
            elif status == "non_castle":
                non_castle += 1
            else:
                malformed += 1
        return tuple(players), non_castle, malformed, None

    def observe_frame(
        self,
        route: CandidateRoute,
        body: bytes,
        *,
        observed_utc: str | None = None,
    ) -> MapSessionEvent:
        """Process one routed frame and return any extracted castle records."""
        if not isinstance(route, CandidateRoute):
            raise ValueError("A candidate route is required")
        if route.module_id != WORLDMAP_MODULE_ID or route.command_id not in (
            CMD_ENTER_ASSIGN_MAP,
            CMD_MOVE_ASSIGN,
            CMD_LEFT_ASSIGN_MAP,
        ):
            return MapSessionEvent(action="unrelated", context=self._context)

        root, error = self._decode_root(body)
        if error is not None or root is None:
            if route.command_id == CMD_ENTER_ASSIGN_MAP:
                self._context = None
                return MapSessionEvent(action="enter_rejected", context=None, error=error)
            if route.command_id == CMD_MOVE_ASSIGN:
                return MapSessionEvent(action="move_rejected", context=self._context, error=error)
            return MapSessionEvent(action="left_rejected", context=self._context, error=error)

        result_code = _strict_int(root.get("result"), minimum=_MIN_INT32, maximum=_MAX_INT32)
        timestamp = _utc_now_iso() if observed_utc is None else observed_utc

        if route.command_id == CMD_ENTER_ASSIGN_MAP:
            if result_code != 0:
                self._context = None
                return MapSessionEvent(
                    action="enter_rejected",
                    context=None,
                    error="invalid_result" if result_code is None else "nonzero_result",
                )
            map_type = _strict_int(root.get("mapType"), minimum=_MIN_INT32, maximum=_MAX_INT32)
            if map_type != MAP_TYPE_WORLD_MAP:
                self._context = None
                return MapSessionEvent(action="enter_rejected", context=None, error="non_world_map")
            server_id = _strict_int(root.get("sid"), minimum=1, maximum=_MAX_INT32)
            if server_id is None:
                self._context = None
                return MapSessionEvent(action="enter_rejected", context=None, error="invalid_sid")
            map_id = _strict_int(root.get("mapId"), minimum=_MIN_INT32, maximum=_MAX_INT32)
            players, non_castle, malformed, content_error = self._extract_entries(
                root.get("content"), server_id=server_id, observed_utc=timestamp,
            )
            if content_error is not None:
                self._context = None
                return MapSessionEvent(action="enter_rejected", context=None, error=content_error)
            self._context = MapSessionContext(
                server_id=server_id, map_type=map_type, map_id=map_id,
            )
            return MapSessionEvent(
                action="enter_opened",
                context=self._context,
                players=players,
                non_castle_entries=non_castle,
                malformed_entries=malformed,
            )

        if route.command_id == CMD_LEFT_ASSIGN_MAP:
            if result_code == 0:
                self._context = None
                return MapSessionEvent(action="left_closed", context=None)
            return MapSessionEvent(
                action="left_rejected",
                context=self._context,
                error="invalid_result" if result_code is None else "nonzero_result",
            )

        # CMD_MOVE_ASSIGN (19/5)
        if result_code == RESULT_KICK_TO_CITY:
            self._context = None
            return MapSessionEvent(action="move_rejected", context=None, error="kicked_to_city")
        if result_code != 0:
            return MapSessionEvent(
                action="move_rejected",
                context=self._context,
                error="invalid_result" if result_code is None else "nonzero_result",
            )
        if self._context is None:
            return MapSessionEvent(action="move_ignored_no_context", context=None)
        players, non_castle, malformed, content_error = self._extract_entries(
            root.get("content"), server_id=self._context.server_id, observed_utc=timestamp,
        )
        if content_error is not None:
            return MapSessionEvent(
                action="move_rejected", context=self._context, error=content_error,
            )
        return MapSessionEvent(
            action="move_ingested",
            context=self._context,
            players=players,
            non_castle_entries=non_castle,
            malformed_entries=malformed,
        )
