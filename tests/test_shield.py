from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest

from pns_map_scanner.shield import (
    format_shield_end_local,
    is_shield_active,
    parse_wire_shield_end_ms,
    shield_cell_state,
)

_TZ_PLUS3 = timezone(timedelta(hours=3))
_BASE_DT = datetime(2026, 12, 14, 21, 5, 30, tzinfo=_TZ_PLUS3)
_BASE_MS = int(_BASE_DT.timestamp() * 1000)


class ShieldHelpersTests(unittest.TestCase):
    def test_parse_wire_shield_end_ms_accepts_only_strict_non_negative_int64(self) -> None:
        self.assertEqual(parse_wire_shield_end_ms(0), 0)
        self.assertEqual(parse_wire_shield_end_ms(_BASE_MS), _BASE_MS)
        self.assertEqual(parse_wire_shield_end_ms((1 << 63) - 1), (1 << 63) - 1)
        for bad in (None, True, False, -1, 1.5, "1765735530000", 1 << 63):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_wire_shield_end_ms(bad))

    def test_is_shield_active_matches_client_lua_predicate(self) -> None:
        self.assertTrue(is_shield_active(_BASE_MS + 1, now_ms=_BASE_MS))
        self.assertFalse(is_shield_active(_BASE_MS, now_ms=_BASE_MS))
        self.assertFalse(is_shield_active(_BASE_MS - 1, now_ms=_BASE_MS))
        self.assertFalse(is_shield_active(0, now_ms=-10))
        self.assertFalse(is_shield_active(None, now_ms=_BASE_MS))
        self.assertFalse(is_shield_active(True, now_ms=0))

    def test_shield_cell_state_formats_active_end_time_and_flips_expired_to_none(self) -> None:
        end_ms = _BASE_MS + 45_000
        text, sort_val, tip = shield_cell_state(end_ms, True, now_ms=_BASE_MS, tz=_TZ_PLUS3)
        self.assertEqual(text, "14.12.2026 21:06:15")
        self.assertEqual(sort_val, end_ms)
        self.assertIn("Щит активен до 14.12.2026 21:06:15", tip)

        for now_after in (end_ms, end_ms + 1):
            with self.subTest(now_after=now_after):
                expired_text, expired_sort, expired_tip = shield_cell_state(
                    end_ms, True, now_ms=now_after, tz=_TZ_PLUS3,
                )
                self.assertEqual(expired_text, "Нет")
                self.assertEqual(expired_sort, 0)
                self.assertIn("Щит истёк: 14.12.2026 21:06:15", expired_tip)

    def test_shield_cell_state_handles_zero_unknown_and_overflow(self) -> None:
        self.assertEqual(shield_cell_state(0, False, now_ms=_BASE_MS), ("Нет", 0, ""))
        self.assertEqual(shield_cell_state(None, False, now_ms=_BASE_MS), ("Нет", 0, ""))
        self.assertEqual(shield_cell_state(None, None, now_ms=_BASE_MS), ("—", None, ""))
        unknown_end = shield_cell_state(None, True, now_ms=_BASE_MS)
        self.assertEqual(unknown_end[:2], ("Есть (срок неизвестен)", None))
        self.assertIsNone(format_shield_end_local((1 << 63) - 1))
        self.assertEqual(shield_cell_state((1 << 63) - 1, True, now_ms=_BASE_MS), ("Неизвестно", None, ""))


if __name__ == "__main__":
    unittest.main()
