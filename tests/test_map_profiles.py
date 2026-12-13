from __future__ import annotations

from dataclasses import asdict
import json
import unittest

from pns_map_scanner.verification import (
    CityCorrespondence, CityReference, CityVerificationSession, verify_city_body,
)


_NAME = "Synthetic Profile 城 🌍"
_IDENTITY_FIELDS = ("id", "playerId", "userId", "uid", "serverId", "regionId", "kingdomId")
_ELEMENT_FIELDS = ("outer.elemId", "outer.elemType")
_CONTEXT_FIELDS = ("root.mapType", "root.mapId", "root.sid")
_KINDS = {"absent", "null", "boolean", "number", "string", "object", "array"}


def _reference(**changes):
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def _entry(*, outer=None, inner=None):
    result = {"x": 123, "y": 456, "content": {"cityLevel": 22, "playerName": _NAME}}
    result.update(outer or {})
    result["content"].update(inner or {})
    return result


def _body(*entries, root=None):
    value = dict(root or {})
    value["content"] = list(entries)
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class CityMapProfilesTests(unittest.TestCase):
    def assert_profile(self, profile, expected_fields):
        self.assertIsInstance(profile, tuple)
        self.assertEqual(len(profile), len(expected_fields))
        categories = dict(label.split(":", 1) for label in profile)
        self.assertEqual(tuple(categories), expected_fields)
        self.assertTrue(set(categories.values()) <= _KINDS)
        return categories

    def assert_no_profiles(self, result):
        self.assertEqual(result.correspondence.outer_element_profile, ())
        self.assertEqual(result.correspondence.map_context_profile, ())

    def test_defaults_empty_and_unique_correspondence_reports_absence(self):
        self.assertEqual(CityCorrespondence().outer_element_profile, ())
        self.assertEqual(CityCorrespondence().map_context_profile, ())
        result = verify_city_body(_body(_entry()), _reference())
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        self.assertEqual(set(self.assert_profile(
            result.correspondence.outer_element_profile, _ELEMENT_FIELDS).values()), {"absent"})
        self.assertEqual(set(self.assert_profile(
            result.correspondence.map_context_profile, _CONTEXT_FIELDS).values()), {"absent"})

    def test_selected_outer_and_direct_root_types_are_separate_from_identity(self):
        item = _entry(outer={"elemId": 987654321, "elemType": "SyntheticElement"})
        result = verify_city_body(_body(item, root={"mapType": 101, "mapId": None, "sid": []}), _reference())
        self.assertEqual(result.correspondence.outer_element_profile,
                         ("outer.elemId:number", "outer.elemType:string"))
        self.assertEqual(result.correspondence.map_context_profile,
                         ("root.mapType:number", "root.mapId:null", "root.sid:array"))
        identity = dict(label.split(":", 1) for label in result.correspondence.identity_profile)
        self.assertEqual(len(identity), 14)
        self.assertEqual(set(identity), {f"{layer}.{field}"
                                        for layer in ("outer", "inner") for field in _IDENTITY_FIELDS})
        self.assertEqual(set(identity.values()), {"absent"})

    def test_each_profile_uses_simple_types_without_coercion_or_numeric_claim(self):
        cases = ((None, "null"), (True, "boolean"), (False, "boolean"),
                 (0, "number"), (-1, "number"), (1 << 63, "number"), (1.5, "number"),
                 ("123", "string"), ({"SyntheticNestedSecret": 123}, "object"), ([123], "array"))
        for value, kind in cases:
            with self.subTest(kind=kind, value_type=type(value).__name__):
                item = _entry(outer={"elemId": value, "elemType": value})
                result = verify_city_body(_body(item, root=dict.fromkeys(("mapType", "mapId", "sid"), value)), _reference())
                self.assertEqual(set(self.assert_profile(
                    result.correspondence.outer_element_profile, _ELEMENT_FIELDS).values()), {kind})
                self.assertEqual(set(self.assert_profile(
                    result.correspondence.map_context_profile, _CONTEXT_FIELDS).values()), {kind})
                self.assertNotIn("positive_integer", repr(result.correspondence.outer_element_profile))

    def test_only_selected_outer_entry_is_used_without_neighbor_or_inner_union(self):
        selected = _entry(outer={"elemId": "SyntheticSelected"},
                          inner={"elemType": 1, "mapType": 2, "mapId": 3, "sid": 17})
        selected["unknown"] = {"elemType": 5}
        neighbor = _entry(outer={"x": 999, "elemId": True, "elemType": True})
        result = verify_city_body(_body(neighbor, selected), _reference())
        self.assertEqual(result.correspondence.outer_element_profile,
                         ("outer.elemId:string", "outer.elemType:absent"))
        self.assertEqual(result.correspondence.map_context_profile,
                         ("root.mapType:absent", "root.mapId:absent", "root.sid:absent"))

    def test_root_context_is_not_collected_from_siblings_nested_objects_or_entry(self):
        item = _entry(outer={"mapType": 1, "mapId": 2, "sid": 17})
        root = {"unknown": {"mapType": 3, "mapId": 4, "sid": 17},
                "players": [{"mapType": 5, "mapId": 6, "sid": 17}]}
        result = verify_city_body(_body(item, root=root), _reference())
        self.assertEqual(result.correspondence.map_context_profile,
                         ("root.mapType:absent", "root.mapId:absent", "root.sid:absent"))

    def test_missing_name_and_no_correspondence_suppress_both_profiles(self):
        item = _entry(outer={"elemId": 987654321, "elemType": 2})
        result = verify_city_body(_body(item, root={"sid": 17}), _reference(player_name=None))
        self.assertEqual(result.correspondence.status, "not_requested")
        self.assert_no_profiles(result)
        for wrong in (_entry(outer={"x": 999}), _entry(inner={"playerName": "Synthetic Other"}),
                      _entry(inner={"cityLevel": 23})):
            result = verify_city_body(_body(wrong, root={"sid": 17}), _reference())
            self.assertEqual(result.correspondence.status, "no_match")
            self.assert_no_profiles(result)

    def test_ambiguous_named_correspondence_suppresses_profiles_even_with_one_strict_match(self):
        result = verify_city_body(_body(_entry(inner={"serverId": 17}),
                                        _entry(inner={"serverId": 18}), root={"sid": 17}), _reference())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.correspondence.status, "ambiguous_match")
        self.assert_no_profiles(result)

    def test_malformed_and_over_limit_entries_suppress_both_profiles(self):
        for bad in (None, [], {}, {"content": []}, {"content": "SyntheticSecret"}):
            with self.subTest(entry_type=type(bad).__name__):
                result = verify_city_body(_body(_entry(), bad, root={"sid": 17}), _reference())
                self.assertEqual(result.correspondence.status, "incomplete")
                self.assert_no_profiles(result)
        resources = [{"content": {"id": index}} for index in range(63)]
        complete = verify_city_body(_body(_entry(), *resources), _reference())
        self.assertEqual(complete.correspondence.status, "unique_name_xy_level")
        self.assert_profile(complete.correspondence.outer_element_profile, _ELEMENT_FIELDS)
        incomplete = verify_city_body(_body(_entry(), *resources, {"content": {}}), _reference())
        self.assertTrue(incomplete.truncated)
        self.assert_no_profiles(incomplete)

    def test_invalid_shapes_duplicate_keys_and_early_limits_suppress_profiles(self):
        payloads = (b"null", b"[]", b"{}", b'{"content":{}}', b"not JSON",
                    _body(_entry()) + b" trailing", b'{"content":[],"sid":1,"sid":2}',
                    b'{"content":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
                    b'{"content":[],"padding":' + b'[' * 33 + b']' * 33 + b'}')
        for payload in payloads:
            with self.subTest(size=len(payload)):
                result = verify_city_body(payload, _reference())
                self.assertIn(result.status, ("invalid_json", "invalid_shape"))
                self.assert_no_profiles(result)

    def test_root_sid_and_outer_elem_id_never_supply_missing_region_or_player_id(self):
        item = _entry(outer={"elemId": 987654321, "elemType": 2})
        result = CityVerificationSession(_reference()).verify(_body(item, root={"sid": 17}))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.entity_profile, ())
        self.assertEqual(result.correspondence.region_check, "absent")
        self.assertIn("playerId:absent", result.correspondence.entity_profile)
        self.assertEqual(result.correspondence.outer_element_profile,
                         ("outer.elemId:number", "outer.elemType:number"))
        self.assertIn("root.sid:number", result.correspondence.map_context_profile)
        self.assertEqual(result.id_observation.status, "invalidated")
        self.assertEqual(result.id_observation.reason, "invalid_player_id")
        self.assertEqual(result.id_observation.observations, 0)
        self.assertEqual(result.id_observation.region_context, "unconfirmed")

    def test_root_sid_cannot_confirm_session_region_with_valid_inner_player_id(self):
        item = _entry(outer={"elemId": 111111111, "elemType": 2}, inner={"playerId": 987654321})
        result = CityVerificationSession(_reference()).verify(_body(item, root={"sid": 17}))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.correspondence.region_check, "absent")
        self.assertEqual(result.id_observation.status, "insufficient")
        self.assertEqual(result.id_observation.region_context, "unconfirmed")

    def test_root_context_cannot_override_conflicting_inner_region(self):
        item = _entry(outer={"elemId": 987654321}, inner={"serverId": 18, "playerId": 987654321})
        result = CityVerificationSession(_reference()).verify(_body(item, root={"sid": 17}))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        self.assertEqual(result.correspondence.region_check, "mismatch")
        self.assertIn("root.sid:number", result.correspondence.map_context_profile)
        self.assertEqual(result.id_observation.status, "invalidated")
        self.assertEqual(result.id_observation.reason, "region_conflict")

    def test_output_profiles_asdict_and_repr_contain_only_fixed_paths_and_types(self):
        first = _entry(outer={"elemId": 876543219, "elemType": "PrivateSyntheticElement"})
        root = {"mapType": 1122334455, "mapId": "PrivateSyntheticMap",
                "sid": {"PrivateSyntheticKey": "PrivateSyntheticValue"}}
        result = verify_city_body(_body(first, root=root), _reference())
        other = verify_city_body(_body(_entry(outer={"elemId": 9988776655, "elemType": "DifferentElement"}),
                                      root={"mapType": 5544332211, "mapId": "DifferentMap", "sid": {}}), _reference())
        self.assertEqual(result, other)
        self.assert_profile(result.correspondence.outer_element_profile, _ELEMENT_FIELDS)
        self.assert_profile(result.correspondence.map_context_profile, _CONTEXT_FIELDS)
        safe = repr(result) + repr(asdict(result)) + json.dumps(asdict(result))
        for private in (_NAME, "876543219", "PrivateSyntheticElement", "1122334455",
                        "PrivateSyntheticMap", "PrivateSyntheticKey", "PrivateSyntheticValue"):
            self.assertNotIn(private, safe)
