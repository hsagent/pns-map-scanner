"""Plain data passed between the map scanner, storage, and Qt views."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Player:
    player_key: int | None = None
    player_name: str = ""
    player_id: str | None = None
    union_id: str | None = None
    union_name: str | None = None
    union_tag: str | None = None
    server_id: int | None = None
    city_level: int | None = None
    x: int | None = None
    y: int | None = None
    shield_end_ms: int | None = None
    observed_has_shield: bool | None = None
    observed_had_fire: bool | None = None
    last_seen_utc: str = ""
    source: str = "manual"


@dataclass(frozen=True)
class PlayerFilter:
    name: str = ""
    alliance: str = ""
    alliance_mode: str = "contains"
    case_sensitive: bool = False
    region: int | None = None
    level_min: int | None = None
    level_max: int | None = None
    shield: str = "all"
    fire: str = "all"


@dataclass(frozen=True)
class ImportResult:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        return self.inserted + self.updated + self.unchanged + self.skipped
