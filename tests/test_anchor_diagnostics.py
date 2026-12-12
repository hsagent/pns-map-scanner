from __future__ import annotations

from dataclasses import FrozenInstanceError, fields
import json
import unittest

from pns_map_scanner.verification import CityReference, verify_city_body


_NAME = "Synthetic Élan 城 🌍"
_ALLOWED = {
    "outer_x": {"match", "mismatch", "absent", "invalid_type", "out_of_range"},
    "outer_y": {"match", "mismatch", "absent", "invalid_type", "out_of_range"},
    "server_id": {"match", "mismatch", "absent", "invalid_type", "out_of_range"},
    "city_level": {"match", "mismatch", "absent", "invalid_type", "out_of_range"},
    "player_name": {"match", "mismatch", "absent", "invalid_type", "not_requested"},
    "footprint_reference": {"contains", "outside", "absent", "invalid"},
}


def _reference(**changes):
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def _entry(*, outer=None, inner=None):
    result = {"x": 123, "y": 456, "content": {
        "serverId": 17, "cityLevel": 22, "playerName": _NAME,
        "playerId": 987654321, "id": 876543219,
        "coords": [{"x": 123, "y": 456}],
    }}
    result.update(outer or {})
    result["content"].update(inner or {})
    return result


def _verify(*entries, reference=None):
    body = json.dumps({"content": list(entries)}, ensure_ascii=False).encode("utf-8")
    return verify_city_body(body, reference or _reference())


def _signatures(result):
    return {frozenset(item.comparisons): item.count for item in result.anchor_diagnostics}


class CityAnchorDiagnosticTests(unittest.TestCase):
    def assertSafeSignatures(self, result):
        self.assertIsInstance(result.anchor_diagnostics, tuple)
        self.assertLessEqual(len(result.anchor_diagnostics), 64)
        self.assertEqual(sum(item.count for item in result.anchor_diagnostics), result.candidates)
        for diagnostic in result.anchor_diagnostics:
            self.assertIsInstance(diagnostic.comparisons, tuple)
            self.assertIs(type(diagnostic.count), int)
            self.assertGreater(diagnostic.count, 0)
            comparison = dict(label.split(":", 1) for label in diagnostic.comparisons)
            self.assertEqual(set(comparison), set(_ALLOWED))
            self.assertEqual(len(diagnostic.comparisons), len(_ALLOWED))
            for field, outcome in comparison.items():
                self.assertIn(outcome, _ALLOWED[field])
            for field in fields(diagnostic):
                self.assertNotIsInstance(getattr(diagnostic, field.name), (bytes, bytearray, list, dict))

    def test_unique_match_records_one_complete_signature(self):
        result = _verify(_entry())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(_signatures(result), {frozenset({
            "outer_x:match", "outer_y:match", "server_id:match",
            "city_level:match", "player_name:match", "footprint_reference:contains",
        }): 1})
        self.assertSafeSignatures(result)
        with self.assertRaises(FrozenInstanceError):
            result.anchor_diagnostics[0].count = 2

    def test_signatures_preserve_same_entry_correlation_and_never_union_matches(self):
        first = _entry(outer={"y": 999}, inner={"cityLevel": 999})
        second = _entry(outer={"x": 999}, inner={"serverId": 999})
        result = _verify(first, second)
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.matching_entries, 0)
        self.assertEqual(result.candidates, 2)
        patterns = _signatures(result)
        self.assertEqual(len(patterns), 2)
        self.assertIn(frozenset({
            "outer_x:match", "outer_y:mismatch", "server_id:match",
            "city_level:mismatch", "player_name:match", "footprint_reference:contains",
        }), patterns)
        self.assertIn(frozenset({
            "outer_x:mismatch", "outer_y:match", "server_id:mismatch",
            "city_level:match", "player_name:match", "footprint_reference:contains",
        }), patterns)
        self.assertFalse(any(all(label.endswith(":match") for label in pattern
                                 if not label.startswith("footprint_reference:")) for pattern in patterns))
        self.assertSafeSignatures(result)

    def test_grouping_counts_equal_comparisons_even_when_values_and_ids_differ(self):
        first = _entry(outer={"x": 901}, inner={"playerName": "Synthetic Other A"})
        second = _entry(outer={"x": 902}, inner={"playerName": "Synthetic Other B",
                                                   "playerId": 11111111, "id": 22222222})
        result = _verify(first, second, _entry())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(sorted(_signatures(result).values()), [1, 2])
        self.assertEqual(result.candidates, 3)
        self.assertSafeSignatures(result)

    def test_duplicate_strict_matches_remain_ambiguous_with_group_count_two(self):
        result = _verify(_entry(), _entry())
        self.assertEqual(result.status, "ambiguous_match")
        self.assertEqual(result.matching_entries, 2)
        self.assertEqual(len(result.anchor_diagnostics), 1)
        self.assertEqual(result.anchor_diagnostics[0].count, 2)
        self.assertEqual(result.checks, ())
        self.assertEqual(result.entity_profile, ())
        self.assertSafeSignatures(result)

    def test_missing_integer_fields_have_absent_status(self):
        for field, label, is_outer in (("x", "outer_x", True), ("y", "outer_y", True),
                                        ("serverId", "server_id", False),
                                        ("cityLevel", "city_level", False)):
            item = _entry()
            del (item if is_outer else item["content"])[field]
            with self.subTest(field=field):
                result = _verify(item)
                self.assertEqual(result.status, "no_match")
                self.assertIn(f"{label}:absent", result.anchor_diagnostics[0].comparisons)
                self.assertSafeSignatures(result)

    def test_boolean_float_string_null_and_containers_are_invalid_integer_types(self):
        for field, label, is_outer in (("x", "outer_x", True), ("y", "outer_y", True),
                                        ("serverId", "server_id", False),
                                        ("cityLevel", "city_level", False)):
            for value in (True, False, 1.0, "123", None, {}, []):
                item = _entry()
                (item if is_outer else item["content"])[field] = value
                with self.subTest(field=field, value_type=type(value).__name__):
                    result = _verify(item)
                    self.assertEqual(result.status, "no_match")
                    self.assertIn(f"{label}:invalid_type", result.anchor_diagnostics[0].comparisons)
                    self.assertSafeSignatures(result)

    def test_integer_ranges_are_distinct_from_mismatching_valid_values(self):
        for field, label, is_outer, minimum in (("x", "outer_x", True, 0),
                                               ("y", "outer_y", True, 0),
                                               ("serverId", "server_id", False, 1),
                                               ("cityLevel", "city_level", False, 1)):
            for value in (minimum - 1, 1 << 31):
                item = _entry()
                (item if is_outer else item["content"])[field] = value
                with self.subTest(field=field, value=value):
                    result = _verify(item)
                    self.assertIn(f"{label}:out_of_range", result.anchor_diagnostics[0].comparisons)
            item = _entry()
            (item if is_outer else item["content"])[field] = (1 << 31) - 1
            result = _verify(item)
            self.assertIn(f"{label}:mismatch", result.anchor_diagnostics[0].comparisons)

    def test_player_name_status_is_exact_and_optional(self):
        for value in (_NAME.lower(), _NAME + " ", "Synthetic E\u0301lan 城 🌍"):
            result = _verify(_entry(inner={"playerName": value}))
            self.assertIn("player_name:mismatch", result.anchor_diagnostics[0].comparisons)
            self.assertEqual(result.status, "no_match")
        for value in (None, True, 123, [], {}):
            result = _verify(_entry(inner={"playerName": value}))
            self.assertIn("player_name:invalid_type", result.anchor_diagnostics[0].comparisons)
        item = _entry()
        del item["content"]["playerName"]
        result = _verify(item)
        self.assertIn("player_name:absent", result.anchor_diagnostics[0].comparisons)
        result = _verify(item, reference=_reference(player_name=None))
        self.assertEqual(result.status, "unique_match")
        self.assertIn("player_name:not_requested", result.anchor_diagnostics[0].comparisons)
        self.assertSafeSignatures(result)

    def test_footprint_reference_is_reported_without_fallback_to_outer_coordinates(self):
        result = _verify(_entry(outer={"x": 999, "y": 999}))
        self.assertEqual(result.status, "no_match")
        self.assertIn("outer_x:mismatch", result.anchor_diagnostics[0].comparisons)
        self.assertIn("outer_y:mismatch", result.anchor_diagnostics[0].comparisons)
        self.assertIn("footprint_reference:contains", result.anchor_diagnostics[0].comparisons)
        result = _verify(_entry(inner={"coords": [{"x": 900, "y": 901}]}))
        self.assertEqual(result.status, "unique_match")
        self.assertIn("footprint_reference:outside", result.anchor_diagnostics[0].comparisons)
        item = _entry()
        del item["content"]["coords"]
        result = _verify(item)
        self.assertIn("footprint_reference:absent", result.anchor_diagnostics[0].comparisons)
        for value in ([], None, {"x": 123, "y": 456},
                      [{"x": True, "y": 456}], [{"x": 123}],
                      [{"x": 123, "y": 456}] * 17):
            result = _verify(_entry(inner={"coords": value}))
            self.assertIn("footprint_reference:invalid", result.anchor_diagnostics[0].comparisons)
            self.assertSafeSignatures(result)

    def test_malformed_entries_and_limit_leave_diagnostics_incomplete_and_bounded(self):
        result = _verify(_entry(), None, {"content": []})
        self.assertEqual(result.status, "incomplete")
        self.assertTrue(result.truncated)
        self.assertEqual(result.candidates, 1)
        self.assertSafeSignatures(result)
        result = _verify(*(_entry() for _ in range(65)))
        self.assertEqual(result.status, "incomplete")
        self.assertTrue(result.truncated)
        self.assertEqual(result.candidates, 64)
        self.assertEqual(result.matching_entries, 64)
        self.assertEqual(result.anchor_diagnostics[0].count, 64)
        self.assertSafeSignatures(result)

    def test_resource_entries_and_unknown_nested_cities_are_not_diagnosed(self):
        resource = {"x": 123, "y": 456, "content": {"id": 77, "unknown": _entry()}}
        result = _verify(resource)
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.candidates, 0)
        self.assertEqual(result.anchor_diagnostics, ())
        result = verify_city_body(b'{"content":[],"secret":"SyntheticSecret"} trailing', _reference())
        self.assertEqual(result.anchor_diagnostics, ())

    def test_diagnostics_contain_only_static_labels_and_counts_not_values(self):
        first = _entry(outer={"x": 998877}, inner={"playerName": "SensitiveSyntheticName",
                                                       "playerId": 1122334455, "id": 2233445566})
        first["SyntheticSecretKey"] = "SyntheticSecretValue"
        second = _entry(outer={"x": 887766}, inner={"playerName": "DifferentSyntheticName",
                                                        "playerId": 9988776655, "id": 8877665544})
        result = _verify(first)
        other = _verify(second)
        self.assertEqual(result.anchor_diagnostics, other.anchor_diagnostics)
        self.assertSafeSignatures(result)
        safe = repr(result)
        for value in (_NAME, "SensitiveSyntheticName", "1122334455", "2233445566",
                      "998877", "SyntheticSecretKey", "SyntheticSecretValue"):
            self.assertNotIn(value, safe)
