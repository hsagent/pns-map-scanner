from __future__ import annotations

from dataclasses import FrozenInstanceError, fields
import json
import unittest

from pns_map_scanner.verification import CityReference, verify_city_body


_SYNTHETIC_NAME = "Synthetic Éclair 城 🌍"


def reference(**changes) -> CityReference:
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_SYNTHETIC_NAME)
    values.update(changes)
    return CityReference(**values)


def entry(*, outer=None, inner=None) -> dict:
    result = {"x": 123, "y": 456, "content": {
        "serverId": 17, "cityLevel": 22, "playerName": _SYNTHETIC_NAME,
        "playerId": 87654321, "id": 98765432,
        "hasShield": True, "hadFire": False, "shieldEnd": 123456789,
        "coords": [{"x": 123, "y": 456}, {"x": 124, "y": 456}],
    }}
    if outer:
        result.update(outer)
    if inner:
        result["content"].update(inner)
    return result


def body(*entries) -> bytes:
    return json.dumps({"content": list(entries)}, ensure_ascii=False).encode("utf-8")


class CityReferenceTests(unittest.TestCase):
    def test_reference_is_frozen_and_repr_does_not_expose_name(self):
        item = reference()
        self.assertNotIn(_SYNTHETIC_NAME, repr(item))
        with self.assertRaises(FrozenInstanceError):
            item.x = 5
        self.assertIsNone(reference(player_name=None).player_name)
        self.assertEqual(reference(x=0, y=0).x, 0)

    def test_reference_uses_bounded_strict_integers(self):
        for field in ("server_id", "city_level", "x", "y"):
            invalid = (-1, True, False, 1.0, "1", None, 1 << 31)
            if field in ("server_id", "city_level"):
                invalid += (0,)
            for value in invalid:
                with self.subTest(field=field, value_type=type(value).__name__):
                    with self.assertRaises(ValueError):
                        reference(**{field: value})
            self.assertEqual(getattr(reference(**{field: (1 << 31) - 1}), field), (1 << 31) - 1)

    def test_reference_name_is_optional_bounded_nonempty_and_control_free(self):
        for value in ("", "x" * 257, "Synthetic\nName", "Synthetic\x00Name",
                      "Synthetic\tName", 123, True):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(ValueError):
                    reference(player_name=value)
        self.assertEqual(len(reference(player_name="é" * 256).player_name), 256)


class CityVerificationTests(unittest.TestCase):
    def test_same_entry_fields_produce_unique_match_without_retaining_values(self):
        result = verify_city_body(body(entry()), reference())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 1)
        self.assertEqual(result.candidates, 1)
        self.assertIsNone(result.error)
        self.assertFalse(result.truncated)
        self.assertIsInstance(result.checks, tuple)
        self.assertIsInstance(result.entity_profile, tuple)
        self.assertIn("playerId:positive_integer", result.entity_profile)
        self.assertEqual(set(result.checks), {
            "outer_x_match", "outer_y_match", "server_id_match",
            "city_level_match", "player_name_match", "outer_within_footprint",
        })
        with self.assertRaises(FrozenInstanceError):
            result.status = "changed"
        for value in (_SYNTHETIC_NAME, "87654321", "98765432", "123456789"):
            self.assertNotIn(value, repr(result))
        for field in fields(result):
            self.assertNotIsInstance(getattr(result, field.name), (bytes, bytearray, dict, list))

    def test_reference_fields_must_cooccur_in_one_entry(self):
        items = (
            entry(inner={"cityLevel": 99}),
            entry(outer={"x": 999}, inner={"cityLevel": 22}),
            entry(inner={"serverId": 999}),
            entry(inner={"playerName": "Different Synthetic"}),
        )
        result = verify_city_body(body(*items), reference())
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.matching_entries, 0)
        self.assertFalse(result.truncated)

    def test_every_required_coordinate_region_level_and_name_is_exact(self):
        cases = (
            entry(outer={"x": 124}), entry(outer={"y": 457}),
            entry(inner={"serverId": 18}), entry(inner={"cityLevel": 23}),
            entry(inner={"playerName": _SYNTHETIC_NAME.lower()}),
            entry(inner={"playerName": _SYNTHETIC_NAME + " "}),
            entry(inner={"playerName": "Synthetic E\u0301clair 城 🌍"}),
        )
        for item in cases:
            with self.subTest(item_kind=next(iter(item))):
                result = verify_city_body(body(item), reference())
                self.assertEqual(result.status, "no_match")
                self.assertEqual(result.matching_entries, 0)

    def test_name_is_not_required_when_reference_name_is_omitted(self):
        item = entry()
        del item["content"]["playerName"]
        result = verify_city_body(body(item), reference(player_name=None))
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 1)
        required = verify_city_body(body(item), reference())
        self.assertEqual(required.status, "no_match")
        self.assertNotIn("player_name_match", result.checks)

    def test_bool_floats_and_strings_do_not_match_integer_fields(self):
        ref = reference(server_id=1, x=1, y=1, city_level=1)
        for field, outer in (("serverId", False), ("cityLevel", False), ("x", True), ("y", True)):
            for wrong in (True, 1.0, "1", None):
                item = entry(outer={"x": 1, "y": 1}, inner={"serverId": 1, "cityLevel": 1})
                (item if outer else item["content"])[field] = wrong
                with self.subTest(field=field, value_type=type(wrong).__name__):
                    result = verify_city_body(body(item), ref)
                    self.assertEqual(result.status, "no_match")
                    self.assertEqual(result.matching_entries, 0)

    def test_duplicate_matching_entries_are_ambiguous(self):
        result = verify_city_body(body(entry(), entry()), reference())
        self.assertEqual(result.status, "ambiguous_match")
        self.assertEqual(result.matching_entries, 2)
        self.assertEqual(result.candidates, 2)
        self.assertFalse(result.truncated)

    def test_unknown_subtrees_are_not_recursively_searched(self):
        item = entry(inner={"cityLevel": 999})
        item["unknown"] = entry()
        item["content"]["unknown"] = entry()
        result = verify_city_body(body(item), reference())
        self.assertEqual(result.status, "no_match")
        nested_root = json.dumps({"unknown": {"content": [entry()]}}).encode("utf-8")
        result = verify_city_body(nested_root, reference())
        self.assertNotEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 0)

    def test_inner_footprint_does_not_override_direct_outer_coordinates(self):
        result = verify_city_body(body(entry(outer={"x": 999, "y": 999})), reference())
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.matching_entries, 0)
        item = entry()
        del item["x"]
        result = verify_city_body(body(item), reference())
        self.assertNotEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 0)

    def test_entity_id_never_becomes_player_id_fallback(self):
        item = entry()
        del item["content"]["playerId"]
        result = verify_city_body(body(item), reference())
        self.assertEqual(result.status, "unique_match")
        self.assertNotIn("playerId:positive_integer", result.entity_profile)
        self.assertIn("playerId:absent", result.entity_profile)
        self.assertFalse(any("98765432" in label for label in result.entity_profile))

    def test_player_id_and_boolean_profiles_preserve_types_without_coercion(self):
        cases = ((True, "boolean"), (0, "number"), (-1, "number"),
                 (1.0, "number"), ("123", "string"), (None, "null"),
                 ({}, "object"), ([], "array"), ((1 << 63), "number"))
        for value, kind in cases:
            with self.subTest(kind=kind):
                result = verify_city_body(body(entry(inner={"playerId": value})), reference())
                self.assertEqual(result.status, "unique_match")
                self.assertIn(f"playerId:{kind}", result.entity_profile)
                self.assertNotIn("playerId:positive_integer", result.entity_profile)
        result = verify_city_body(body(entry(inner={"hasShield": 1, "hadFire": "false"})), reference())
        self.assertIn("hasShield:number", result.entity_profile)
        self.assertIn("hadFire:string", result.entity_profile)
        self.assertNotIn("hasShield:boolean", result.entity_profile)
        self.assertNotIn("hadFire:boolean", result.entity_profile)

    def test_footprint_is_bounded_strict_and_reported_only_as_checks_and_types(self):
        for footprint in ([{"x": 900, "y": 901}],):
            result = verify_city_body(body(entry(inner={"coords": footprint})), reference())
            self.assertEqual(result.status, "unique_match")
            self.assertIn("outer_outside_footprint", result.checks)
            self.assertIn("coords:xy_array", result.entity_profile)
        for footprint in ([], [{"x": True, "y": 456}], [{"x": 123}],
                          [{"x": 123, "y": 456}] * 17,
                          {"x": 123, "y": 456}, "synthetic", None):
            with self.subTest(footprint_type=type(footprint).__name__):
                result = verify_city_body(body(entry(inner={"coords": footprint})), reference())
                self.assertEqual(result.status, "unique_match")
                self.assertIn("footprint_invalid", result.checks)
                self.assertNotIn("coords:xy_array", result.entity_profile)
        item = entry()
        del item["content"]["coords"]
        result = verify_city_body(body(item), reference())
        self.assertIn("footprint_absent", result.checks)
        self.assertIn("coords:absent", result.entity_profile)
        result = verify_city_body(body(entry(inner={"coords": [{"x": 123, "y": 456}] * 16})), reference())
        self.assertIn("coords:xy_array", result.entity_profile)

    def test_invalid_shapes_and_bad_entries_never_produce_unique_match(self):
        for value in (None, 123, [], {"content": {}}, {"content": "[]"}, {}):
            with self.subTest(shape_type=type(value).__name__):
                result = verify_city_body(json.dumps(value).encode(), reference())
                self.assertIn(result.status, ("invalid_json", "invalid_shape"))
                self.assertIsNotNone(result.error)
                self.assertEqual(result.matching_entries, 0)
                self.assertEqual(result.checks, ())
                self.assertEqual(result.entity_profile, ())
        for bad in (None, [], {}, {"content": []}, {"content": "secret"}):
            with self.subTest(entry_type=type(bad).__name__):
                result = verify_city_body(body(entry(), bad), reference())
                self.assertEqual(result.status, "incomplete")
                self.assertTrue(result.truncated)
                self.assertEqual(result.checks, ())
                self.assertEqual(result.entity_profile, ())

    def test_resource_entries_without_player_anchors_are_not_candidates(self):
        result = verify_city_body(body({"x": 123, "y": 456, "content": {"id": 77}}), reference())
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.candidates, 0)
        self.assertEqual(result.checks, ())
        self.assertEqual(result.entity_profile, ())

    def test_invalid_json_rejects_the_whole_body_and_never_promotes_nested_entries(self):
        valid = body(entry())
        invalid = (
            b"prefix " + valid, valid + b" trailing SyntheticSecret", valid + valid,
            b'{"content":[],"content":[]}',
            b'{"content":[],"value":NaN}',
            b'{"content":[],"value":Infinity}',
            b'{"content":[],"value":1e9999}',
            b'{"content":[],"value":"\xff"}',
            b'{"content":[{"content":{"playerName":"SyntheticSecret"}}]',
        )
        for payload in invalid:
            with self.subTest(size=len(payload)):
                result = verify_city_body(payload, reference())
                self.assertEqual(result.status, "invalid_json")
                self.assertIsNotNone(result.error)
                self.assertEqual(result.matching_entries, 0)
                self.assertNotIn("SyntheticSecret", repr(result))

    def test_more_than_sixty_four_entries_is_incomplete_not_unique(self):
        result = verify_city_body(body(entry(), *({} for _ in range(64))), reference())
        self.assertEqual(result.status, "incomplete")
        self.assertTrue(result.truncated)
        self.assertNotEqual(result.status, "unique_match")

    def test_sixty_four_entries_with_one_matching_entity_is_not_truncated(self):
        result = verify_city_body(body(entry(), *(entry(inner={"cityLevel": 99}) for _ in range(63))), reference())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.matching_entries, 1)
        self.assertFalse(result.truncated)

    def test_large_and_deep_bodies_do_not_produce_a_match(self):
        for payload in (b'{"content":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
                        b'{"content":[],"padding":' + b'[' * 33 + b']' * 33 + b'}'):
            with self.subTest(size=len(payload)):
                result = verify_city_body(payload, reference())
                self.assertTrue(result.truncated)
                self.assertNotEqual(result.status, "unique_match")
                self.assertEqual(result.matching_entries, 0)
                self.assertIsNotNone(result.error)

    def test_diagnostic_output_does_not_echo_unknown_keys_or_reference_values(self):
        item = entry()
        item["UnreviewedSyntheticKey"] = "SyntheticSecretValue"
        item["content"]["accountToken"] = {"SyntheticSecretNestedKey": "HiddenSecret"}
        result = verify_city_body(body(item), reference())
        self.assertEqual(result.status, "unique_match")
        safe = repr(result) + repr(result.checks) + repr(result.entity_profile)
        for value in ("UnreviewedSyntheticKey", "SyntheticSecretValue",
                      "SyntheticSecretNestedKey", "HiddenSecret", _SYNTHETIC_NAME):
            self.assertNotIn(value, safe)
        altered = entry(inner={"playerId": 11111111, "id": 22222222, "shieldEnd": 33333333})
        self.assertEqual(result, verify_city_body(body(altered), reference()))
