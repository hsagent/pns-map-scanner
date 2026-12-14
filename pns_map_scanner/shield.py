"""Offline shield expiration evaluation and display formatting.

Client Lua TextAssets (E-049: WorldMapWarManager, WorldMapNameLabelItem,
CityBuffData) compare content.shieldEnd directly against millisecond server
time (shieldEnd > curTime -> active; curTime >= shieldEnd -> expired) and
divide (shieldEnd - curTime) by 1000 for HH:MM:SS display. Legacy PlayersDB.db
uses the same Unix millisecond unit.
"""

from __future__ import annotations

from datetime import datetime, tzinfo
import time

_MAX_SHIELD_MS = (1 << 63) - 1


def current_time_ms() -> int:
    """Return current wall-clock Unix time in milliseconds."""
    return int(time.time() * 1000)


def parse_wire_shield_end_ms(value: object) -> int | None:
    """Validate strict non-negative integer millisecond shieldEnd from wire JSON."""
    if type(value) is int and 0 <= value <= _MAX_SHIELD_MS:
        return value
    return None


def is_shield_active(shield_end_ms: int | None, *, now_ms: int) -> bool:
    """Return True iff a positive millisecond shield timestamp lies after now_ms."""
    return type(shield_end_ms) is int and shield_end_ms > 0 and shield_end_ms > now_ms


def format_shield_end_local(
    shield_end_ms: int | None,
    *,
    tz: tzinfo | None = None,
) -> str | None:
    """Format a positive Unix millisecond timestamp in local (or supplied) timezone."""
    if type(shield_end_ms) is not int or shield_end_ms <= 0:
        return None
    try:
        dt = datetime.fromtimestamp(shield_end_ms / 1000, tz=tz)
        if tz is None:
            dt = dt.astimezone()
        return dt.strftime("%d.%m.%Y %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        return None


def shield_cell_state(
    shield_end_ms: int | None,
    observed_has_shield: bool | None,
    *,
    now_ms: int,
    tz: tzinfo | None = None,
) -> tuple[str, int | None, str]:
    """Compute (display_text, sort_value, tooltip) for the table 'Щит до' column.

    While shield_end_ms > now_ms, displays the local expiration timestamp.
    Once now_ms >= shield_end_ms, transitions the cell text to 'Нет'.
    """
    if shield_end_ms is None:
        if observed_has_shield is True:
            return (
                "Есть (срок неизвестен)",
                None,
                "Наблюдался активный щит без известного времени окончания.",
            )
        if observed_has_shield is False:
            return ("Нет", 0, "")
        return ("—", None, "")

    if type(shield_end_ms) is not int or shield_end_ms <= 0:
        return ("Нет", 0, "")

    formatted = format_shield_end_local(shield_end_ms, tz=tz)
    if formatted is None:
        return ("Неизвестно", None, "")

    if shield_end_ms > now_ms:
        return (
            formatted,
            shield_end_ms,
            f"Щит активен до {formatted} (местное время).",
        )

    return (
        "Нет",
        0,
        f"Щит истёк: {formatted} (местное время).",
    )
