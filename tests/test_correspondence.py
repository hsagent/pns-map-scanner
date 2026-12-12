from __future__ import annotations

from dataclasses import FrozenInstanceError, fields
import json
import unittest

from pns_map_scanner.verification import (
    CityCorrespondence, CityReference, CityVerification, verify_city_body,
)


_NAME = "Synthetic Élan 城 🌍"
_PROFILE_FIELDS = {
    "playerId", "id", "unionId", "shieldEnd", "hasShield", "hadFire", "coords",
}
_PROFILE_KINDS = {
    "absent", "null", "boolean", "number", "string", "object", "array",
    "positive_integer", "xy_array",
}


def _reference(**changes) -> CityReference:
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def _entry(*, outer=None, inner=None) -> dict:
    result = {
        "x": 123, "y": 456,
        "content": {
            "serverId": 17, "cityLevel": 22, "playerName": _NAME,
            "playerId": 987654321, "id": 876543219,
            "hasShield": True, "hadFire": False, "shieldEnd": 123456789,
            "coords": [{"x": 123, "y": 456}],
        },
    }
    result.update(outer or {})
    result["content"].update(inner or {})
    return result


def _body(*entries) -> bytes:
    return json.dumps({"content": list(entries)}, ensure_ascii=False).encode("utf-8")


def _verify(*entries, reference=None) -> CityVerification:
    return verify_city_body(_body(*entries), reference or _reference())


class CityCorrespondenceTests(unittest.TestCase):
    def assertNoSelectedProfile(self, result, status, matching_entries=0):
        correspondence = result.correspondence
        self.assertEqual(correspondence.status, status)
        self.assertEqual(correspondence.matching_entries, matching_entries)
        self.assertEqual(correspondence.region_check, "unconfirmed")
        self.assertEqual(correspondence.entity_profile, ())

    def assertStaticProfile(self, correspondence):
        self.assertIsInstance(correspondence.entity_profile, tuple)
        profile = dict(label.split(":", 1) for label in correspondence.entity_profile)
        self.assertEqual(set(profile), _PROFILE_FIELDS)
        self.assertEqual(len(correspondence.entity_profile), len(_PROFILE_FIELDS))
        for kind in profile.values():
            self.assertIn(kind, _PROFILE_KINDS)
        for field in fields(correspondence):
            self.assertNotIsInstance(getattr(correspondence, field.name), (bytes, bytearray, dict, list))

    def test_unavailable_default_is_frozen_and_attached_to_early_results(self):
        default = CityCorrespondence()
        self.assertEqual(default, CityCorrespondence("unavailable", 0, "unconfirmed", ()))
        self.assertEqual(CityVerification("invalid_json").correspondence, default)
        with self.assertRaises(FrozenInstanceError):
            default.status = "unique_name_xy_level"

    def test_one_exact_entry_reports_correspondence_and_preserves_strict_match(self):
        result = _verify(_entry())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 1)
        self.assertIn("server_id_match", result.checks)
        correspondence = result.correspondence
        self.assertEqual(correspondence.status, "unique_name_xy_level")
        self.assertEqual(correspondence.matching_entries, 1)
        self.assertEqual(correspondence.region_check, "match")
        self.assertEqual(correspondence.entity_profile, result.entity_profile)
        self.assertStaticProfile(correspondence)

    def test_missing_region_is_separate_from_name_xy_level_correspondence(self):
        item = _entry()
        del item["content"]["serverId"]
        result = _verify(item)
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.matching_entries, 0)
        self.assertEqual(result.entity_profile, ())
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        self.assertEqual(result.correspondence.matching_entries, 1)
        self.assertEqual(result.correspondence.region_check, "absent")
        self.assertStaticProfile(result.correspondence)

    def test_contradictory_region_does_not_change_strict_result(self):
        result = _verify(_entry(inner={"serverId": 18}))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.matching_entries, 0)
        self.assertEqual(result.checks, ())
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        self.assertEqual(result.correspondence.region_check, "mismatch")
        self.assertStaticProfile(result.correspondence)

    def test_region_comparison_rejects_coercion_and_out_of_range_values(self):
        cases = (
            (True, "invalid_type"), (False, "invalid_type"),
            (17.0, "invalid_type"), ("17", "invalid_type"),
            (None, "invalid_type"), ({}, "invalid_type"), ([], "invalid_type"),
            (0, "out_of_range"), (-1, "out_of_range"), (1 << 31, "out_of_range"),
        )
        for value, check in cases:
            with self.subTest(value_type=type(value).__name__, check=check):
                result = _verify(_entry(inner={"serverId": value}))
                self.assertEqual(result.status, "no_match")
                self.assertEqual(result.correspondence.status, "unique_name_xy_level")
                self.assertEqual(result.correspondence.region_check, check)
                self.assertStaticProfile(result.correspondence)

    def test_name_is_required_for_correspondence_even_when_strict_match_is_unique(self):
        item = _entry()
        del item["content"]["playerName"]
        result = _verify(item, reference=_reference(player_name=None))
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 1)
        self.assertNoSelectedProfile(result, "not_requested")
        self.assertNoSelectedProfile(_verify(reference=_reference(player_name=None)), "not_requested")

    def test_name_is_exact_without_tag_stripping_casefolding_or_unicode_normalization(self):
        wrong_names = (
            "[SYN]" + _NAME, _NAME.lower(), _NAME + " ",
            "Synthetic E\u0301lan 城 🌍", None, 123, True, {}, [],
        )
        for name in wrong_names:
            with self.subTest(name_type=type(name).__name__):
                self.assertNoSelectedProfile(_verify(_entry(inner={"playerName": name})), "no_match")
        item = _entry()
        del item["content"]["playerName"]
        self.assertNoSelectedProfile(_verify(item), "no_match")
        tagged = "[SYN]" + _NAME
        result = _verify(_entry(inner={"playerName": tagged}), reference=_reference(player_name=tagged))
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")

    def test_outer_coordinates_and_level_are_exact_and_footprint_is_not_a_fallback(self):
        for field, outer, expected in (("x", True, 123), ("y", True, 456), ("cityLevel", False, 22)):
            for value in (expected + 1, True, float(expected), str(expected), None, -1, 1 << 31):
                item = _entry()
                (item if outer else item["content"])[field] = value
                with self.subTest(field=field, value_type=type(value).__name__):
                    self.assertNoSelectedProfile(_verify(item), "no_match")
            item = _entry()
            del (item if outer else item["content"])[field]
            with self.subTest(field=field, missing=True):
                self.assertNoSelectedProfile(_verify(item), "no_match")
        result = _verify(_entry(outer={"x": 999, "y": 999}))
        self.assertNoSelectedProfile(result, "no_match")
        result = _verify(_entry(inner={"coords": [{"x": 900, "y": 901}]}))
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")

    def test_matches_cannot_be_assembled_across_entries_or_unknown_subtrees(self):
        first = _entry(outer={"y": 999})
        second = _entry(outer={"x": 999}, inner={"cityLevel": 999})
        third = _entry(inner={"playerName": "Synthetic Other"})
        first["content"]["unknown"] = _entry()
        result = _verify(first, second, third)
        self.assertEqual(result.status, "no_match")
        self.assertNoSelectedProfile(result, "no_match")
        nested = {"x": 123, "y": 456, "content": {"unknown": _entry()}}
        self.assertNoSelectedProfile(_verify(nested), "no_match")

    def test_duplicate_correspondences_are_ambiguous_even_with_one_strict_match(self):
        result = _verify(_entry(), _entry(inner={"serverId": 18}))
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 1)
        self.assertNoSelectedProfile(result, "ambiguous_match", 2)
        result = _verify(_entry(), _entry())
        self.assertEqual(result.status, "ambiguous_match")
        self.assertNoSelectedProfile(result, "ambiguous_match", 2)

    def test_malformed_entry_prevents_unique_correspondence_and_suppresses_profile(self):
        for malformed in (None, [], {}, {"content": []}, {"content": "SyntheticSecret"}):
            with self.subTest(entry_type=type(malformed).__name__):
                result = _verify(_entry(), malformed)
                self.assertEqual(result.status, "incomplete")
                self.assertTrue(result.truncated)
                self.assertNoSelectedProfile(result, "incomplete", 1)
        self.assertNoSelectedProfile(_verify(None), "incomplete")

    def test_entry_limit_suppresses_profile_but_exact_limit_remains_complete(self):
        resources = [{"content": {"id": index}} for index in range(63)]
        result = _verify(_entry(), *resources)
        self.assertFalse(result.truncated)
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        self.assertStaticProfile(result.correspondence)
        result = _verify(_entry(), *resources, _entry())
        self.assertEqual(result.status, "incomplete")
        self.assertTrue(result.truncated)
        self.assertNoSelectedProfile(result, "incomplete", 1)

    def test_invalid_json_and_invalid_root_shape_leave_correspondence_unavailable(self):
        invalid_bodies = (
            b"not JSON", _body(_entry()) + b" trailing",
            b'{"content":[],"content":[]}', b'{"content":[],"value":NaN}',
            b'{"content":[],"value":1e9999}', b'{"content":[],"value":"\xff"}',
            b'{"content":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
            b'{"content":[],"padding":' + b'[' * 33 + b']' * 33 + b'}',
        )
        for body in invalid_bodies + ("not bytes", None):
            with self.subTest(body_type=type(body).__name__):
                result = verify_city_body(body, _reference())
                self.assertEqual(result.status, "invalid_json")
                self.assertNoSelectedProfile(result, "unavailable")
        for root in (None, [], 1, {}, {"content": {}}, {"content": "[]"}):
            result = verify_city_body(json.dumps(root).encode(), _reference())
            self.assertEqual(result.status, "invalid_shape")
            self.assertNoSelectedProfile(result, "unavailable")

    def test_profile_reports_field_types_without_entity_id_as_player_id_fallback(self):
        item = _entry()
        del item["content"]["playerId"]
        result = _verify(item)
        profile = result.correspondence.entity_profile
        self.assertIn("playerId:absent", profile)
        self.assertIn("id:number", profile)
        self.assertNotIn("playerId:positive_integer", profile)
        cases = ((True, "boolean"), (0, "number"), (1 << 63, "number"),
                 ("123", "string"), (None, "null"), ({}, "object"), ([], "array"))
        for value, kind in cases:
            with self.subTest(kind=kind):
                result = _verify(_entry(inner={"playerId": value, "shieldEnd": "unknown unit"}))
                self.assertIn(f"playerId:{kind}", result.correspondence.entity_profile)
                self.assertIn("shieldEnd:string", result.correspondence.entity_profile)
                self.assertStaticProfile(result.correspondence)

    def test_returned_correspondence_contains_only_static_labels_and_counts(self):
        first = _entry()
        first["UnreviewedSyntheticKey"] = "SyntheticSecretValue"
        first["content"]["accountToken"] = {"SyntheticSecretNestedKey": "HiddenSecret"}
        result = _verify(first)
        other = _verify(_entry(inner={"playerId": 1122334455, "id": 2233445566,
                                            "shieldEnd": 3344556677}))
        self.assertEqual(result.correspondence, other.correspondence)
        self.assertStaticProfile(result.correspondence)
        safe = repr(result) + repr(result.correspondence.entity_profile)
        for value in (_NAME, "987654321", "876543219", "123456789",
                      "UnreviewedSyntheticKey", "SyntheticSecretValue",
                      "SyntheticSecretNestedKey", "HiddenSecret", "accountToken"):
            self.assertNotIn(value, safe)
