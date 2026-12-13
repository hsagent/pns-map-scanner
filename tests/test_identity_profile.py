from __future__ import annotations

from dataclasses import asdict
import json
import unittest

from pns_map_scanner.verification import (
    CityCorrespondence, CityReference, CityVerificationSession, verify_city_body,
)


_NAME = "Synthetic Élan 城 🌍"
_FIELDS = ("id", "playerId", "userId", "uid", "serverId", "regionId", "kingdomId")
_KINDS = {"absent", "null", "boolean", "number", "string", "object", "array"}


def _reference(**changes) -> CityReference:
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def _entry(*, outer=None, inner=None) -> dict:
    item = {"x": 123, "y": 456, "content": {"cityLevel": 22, "playerName": _NAME}}
    item.update(outer or {})
    item["content"].update(inner or {})
    return item


def _body(*entries) -> bytes:
    return json.dumps({"content": list(entries)}, ensure_ascii=False).encode("utf-8")


def _verify(*entries, reference=None):
    return verify_city_body(_body(*entries), reference or _reference())


class CityIdentityProfileTests(unittest.TestCase):
    def assertStaticProfile(self, profile):
        self.assertIsInstance(profile, tuple)
        self.assertEqual(len(profile), 2 * len(_FIELDS))
        categories = dict(label.split(":", 1) for label in profile)
        self.assertEqual(set(categories), {f"{layer}.{field}"
                                          for layer in ("outer", "inner") for field in _FIELDS})
        self.assertTrue(set(categories.values()) <= _KINDS)
        return categories

    def test_default_and_unique_absent_identity_fields_are_explicit(self):
        self.assertEqual(CityCorrespondence().identity_profile, ())
        result = _verify(_entry())
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        profile = self.assertStaticProfile(result.correspondence.identity_profile)
        self.assertEqual(set(profile.values()), {"absent"})

    def test_outer_and_inner_layers_report_each_field_independently(self):
        outer = dict(zip(_FIELDS, (101, None, True, 2.5, "SyntheticRegion", {}, [])))
        inner = dict(zip(_FIELDS, ([], {}, "SyntheticUser", 3.5, False, None, 202)))
        result = _verify(_entry(outer=outer, inner=inner))
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        profile = self.assertStaticProfile(result.correspondence.identity_profile)
        self.assertEqual(tuple(profile[f"outer.{field}"] for field in _FIELDS),
                         ("number", "null", "boolean", "number", "string", "object", "array"))
        self.assertEqual(tuple(profile[f"inner.{field}"] for field in _FIELDS),
                         ("array", "object", "string", "number", "boolean", "null", "number"))

    def test_all_identity_fields_use_only_simple_types_without_numeric_claims(self):
        cases = ((None, "null"), (True, "boolean"), (False, "boolean"),
                 (1, "number"), (0, "number"), (-1, "number"),
                 ((1 << 63), "number"), (1.5, "number"), ("123", "string"),
                 ({"SyntheticNestedKey": 123}, "object"), ([1, 2], "array"))
        for value, kind in cases:
            with self.subTest(kind=kind, value_type=type(value).__name__):
                values = dict.fromkeys(_FIELDS, value)
                result = _verify(_entry(outer=values, inner=values))
                profile = self.assertStaticProfile(result.correspondence.identity_profile)
                self.assertEqual(set(profile.values()), {kind})
                self.assertNotIn("positive_integer", repr(result.correspondence.identity_profile))

    def test_profile_is_from_selected_entry_without_neighbor_field_union(self):
        selected = _entry(outer={"id": 123456789}, inner={"userId": "SyntheticSelectedUser"})
        neighbor = _entry(outer={field: True for field in _FIELDS},
                          inner={field: ["SyntheticNeighbor"] for field in _FIELDS})
        neighbor["x"] = 999
        result = _verify(neighbor, selected)
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        profile = self.assertStaticProfile(result.correspondence.identity_profile)
        expected = {f"{layer}.{field}": "absent"
                    for layer in ("outer", "inner") for field in _FIELDS}
        expected.update({"outer.id": "number", "inner.userId": "string"})
        self.assertEqual(profile, expected)

    def test_unknown_nested_identity_fields_are_not_recursively_promoted(self):
        item = _entry()
        item["unknown"] = {field: 987654321 for field in _FIELDS}
        item["content"]["unknown"] = {field: 876543219 for field in _FIELDS}
        item["content"]["coords"] = [{"x": 123, "y": 456, "playerId": 765432198}]
        profile = self.assertStaticProfile(_verify(item).correspondence.identity_profile)
        self.assertEqual(set(profile.values()), {"absent"})

    def test_region_conflict_does_not_suppress_complete_named_correspondence_profile(self):
        for region in (18, True, "17", 0):
            with self.subTest(region_type=type(region).__name__):
                result = _verify(_entry(outer={"serverId": 17}, inner={"serverId": region}))
                self.assertEqual(result.status, "no_match")
                self.assertEqual(result.correspondence.status, "unique_name_xy_level")
                profile = self.assertStaticProfile(result.correspondence.identity_profile)
                self.assertEqual(profile["outer.serverId"], "number")
                self.assertNotIn(result.correspondence.region_check, ("match", "absent"))

    def test_missing_requested_name_or_no_correspondence_suppresses_profile(self):
        result = _verify(_entry(inner={"serverId": 17, "playerId": 123456789}),
                         reference=_reference(player_name=None))
        self.assertEqual(result.correspondence.status, "not_requested")
        self.assertEqual(result.correspondence.identity_profile, ())
        for item in (_entry(outer={"x": 999}), _entry(inner={"playerName": "Synthetic Other"}),
                     {"x": 123, "y": 456, "content": {"id": 123456789}}):
            result = _verify(item)
            self.assertEqual(result.correspondence.status, "no_match")
            self.assertEqual(result.correspondence.identity_profile, ())

    def test_ambiguous_correspondence_suppresses_both_identity_layers(self):
        result = _verify(_entry(outer={"id": 123456789}), _entry(inner={"playerId": 987654321}))
        self.assertEqual(result.correspondence.status, "ambiguous_match")
        self.assertEqual(result.correspondence.matching_entries, 2)
        self.assertEqual(result.correspondence.identity_profile, ())

    def test_malformed_or_truncated_entries_suppress_selected_identity_profile(self):
        for malformed in (None, [], {}, {"content": []}):
            with self.subTest(entry_type=type(malformed).__name__):
                result = _verify(_entry(outer={"id": 123456789}), malformed)
                self.assertEqual(result.correspondence.status, "incomplete")
                self.assertEqual(result.correspondence.identity_profile, ())
        result = _verify(_entry(), *({"content": {"id": index}} for index in range(64)))
        self.assertTrue(result.truncated)
        self.assertEqual(result.correspondence.identity_profile, ())

    def test_invalid_root_and_early_json_limits_never_expose_identity_profile(self):
        invalid_shapes = (b"null", b"[]", b"{}", b'{"content":{}}')
        invalid_json = (b"not JSON", b'{"content":[],"content":[]}',
                        b'{"content":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
                        b'{"content":[],"padding":' + b'[' * 33 + b']' * 33 + b'}')
        for body in invalid_shapes + invalid_json:
            with self.subTest(body_size=len(body)):
                result = verify_city_body(body, _reference())
                self.assertIn(result.status, ("invalid_shape", "invalid_json"))
                self.assertEqual(result.correspondence.status, "unavailable")
                self.assertEqual(result.correspondence.identity_profile, ())

    def test_public_profile_and_asdict_contain_static_types_without_values(self):
        first = _entry(outer={field: 123456789 for field in _FIELDS},
                       inner={field: "PrivateSyntheticIdentity" for field in _FIELDS})
        first["PrivateSyntheticKey"] = "PrivateSyntheticValue"
        first["content"]["unknown"] = {"PrivateSyntheticNested": "PrivateSyntheticSecret"}
        second = _entry(outer={field: 987654321 for field in _FIELDS},
                        inner={field: "DifferentSyntheticIdentity" for field in _FIELDS})
        result = _verify(first)
        other = _verify(second)
        self.assertEqual(result.correspondence.identity_profile, other.correspondence.identity_profile)
        self.assertStaticProfile(result.correspondence.identity_profile)
        safe = repr(result) + repr(asdict(result)) + repr(asdict(result.correspondence))
        for private in (_NAME, "123456789", "PrivateSyntheticIdentity", "PrivateSyntheticKey",
                        "PrivateSyntheticValue", "PrivateSyntheticNested", "PrivateSyntheticSecret"):
            self.assertNotIn(private, safe)

    def test_outer_id_and_inner_user_id_never_become_session_player_id(self):
        for item in (_entry(outer={"id": 123456789}),
                     _entry(inner={"userId": 123456789}),
                     _entry(outer={"id": 123456789}, inner={"userId": 987654321})):
            with self.subTest(has_outer_id="id" in item, has_inner_user_id="userId" in item["content"]):
                result = CityVerificationSession(_reference()).verify(_body(item))
                self.assertEqual(result.correspondence.status, "unique_name_xy_level")
                profile = self.assertStaticProfile(result.correspondence.identity_profile)
                self.assertEqual(profile["inner.playerId"], "absent")
                self.assertEqual(result.id_observation.status, "invalidated")
                self.assertEqual(result.id_observation.reason, "invalid_player_id")
                self.assertEqual(result.id_observation.observations, 0)
