from __future__ import annotations

from dataclasses import fields, replace
import json
import unittest

from pns_map_scanner.schema import ShapeCatalog, ShapeLimits, describe_json_body


def describe(value, **limits):
    return describe_json_body(
        json.dumps(value, ensure_ascii=False).encode("utf-8"),
        limits=replace(ShapeLimits(), **limits),
    )


class JsonShapeTests(unittest.TestCase):
    def test_reviewed_map_element_and_context_labels_retain_only_paths_and_types(self):
        result = describe({"mapType": 1122334455, "mapId": "SyntheticPrivateMap", "sid": None,
                           "content": [{"elemId": 9988776655, "elemType": True,
                                        "UnreviewedSyntheticMapKey": "SyntheticPrivateValue"}]})
        for label in ("$.mapType:number", "$.mapId:string", "$.sid:null",
                      "$.content[].elemId:number", "$.content[].elemType:boolean",
                      "$.content[].{*}:string"):
            self.assertIn(label, result.paths)
        for private in ("1122334455", "SyntheticPrivateMap", "9988776655",
                        "UnreviewedSyntheticMapKey", "SyntheticPrivateValue"):
            self.assertNotIn(private, repr(result))

    def test_map_labels_are_visible_but_values_and_player_mapping_are_not_retained(self):
        result = describe({"user": {"account": {"players": [{
            "id": 987654321, "name": "Synthetic Player 🌍", "shieldEnd": 123456,
            "hadFire": True, "unionId": "SyntheticUnion", "serverId": 42,
            "cityLevel": 20, "x": 12, "y": 34,
        }]}}})
        prefix = "$.user.account.players[]"
        for suffix, kind in (
            ("id", "number"), ("name", "string"), ("shieldEnd", "number"),
            ("hadFire", "boolean"), ("unionId", "string"), ("serverId", "number"),
            ("cityLevel", "number"), ("x", "number"), ("y", "number"),
        ):
            self.assertIn(f"{prefix}.{suffix}:{kind}", result.paths)
        self.assertFalse(result.truncated)
        self.assertIsNone(result.error)
        for value in ("987654321", "Synthetic Player", "123456", "SyntheticUnion"):
            self.assertNotIn(value, repr(result))

    def test_unknown_subtrees_are_traversed_with_canonical_labels(self):
        result = describe({"unreviewedMapEnvelope": {"anotherLabel": {
            "players": [{"id": 1, "x": 2, "y": 3}],
        }}})
        self.assertIn("$.{*}.{*}.players[].id:number", result.paths)
        self.assertNotIn("unreviewedMapEnvelope", repr(result))
        self.assertNotIn("anotherLabel", repr(result))

    def test_dynamic_keys_do_not_leak_even_when_they_look_like_identifiers(self):
        keys = ("99999999", "00112233-aabb-ccdd-eeff-001122334455", "a" * 32,
                "SyntheticPlayer", "player12345", "Синтетический", "bad.key\n")
        first = describe({"players": {key: {"id": 1, "x": 5} for key in keys}})
        second = describe({"players": {"DifferentSynthetic": {"x": 8, "id": 2}}})
        self.assertEqual(first, second)
        self.assertIn("$.players.{*}.id:number", first.paths)
        for key in keys:
            self.assertNotIn(key, repr(first))

    def test_canonical_keys_merge_types_and_children_without_overwriting(self):
        result = describe({"players": {
            "101": {"x": 1}, "202": {"y": 2}, "303": False, "404": None,
        }})
        for path in ("$.players.{*}:object", "$.players.{*}:boolean",
                     "$.players.{*}:null", "$.players.{*}.x:number",
                     "$.players.{*}.y:number"):
            self.assertIn(path, result.paths)

    def test_sensitive_fields_are_redacted_without_hiding_account_or_user(self):
        result = describe({"account": {
            "accessToken": {"players": [{"id": "SyntheticSecret"}]},
            "PASSWORD": "AnotherSyntheticSecret", "authorization": "SecretAuthValue",
            "session_id": "SecretSessionValue", "email": "synthetic@example.invalid",
            "user": {"id": 5, "name": "VisibleValueIsNotStored"},
        }})
        self.assertIn("$.account.{redacted}:redacted", result.paths)
        self.assertIn("$.account.user.id:number", result.paths)
        self.assertFalse(any("players" in path for path in result.paths))
        for value in ("SyntheticSecret", "SecretAuthValue", "accessToken", "PASSWORD",
                      "authorization", "session_id", "example.invalid", "VisibleValue"):
            self.assertNotIn(value, repr(result))

    def test_mixed_arrays_empty_containers_null_and_bool_have_distinct_types(self):
        result = describe([True, False, 0, 1.5, None, "value", [], {}, {"x": 1}])
        for kind in ("boolean", "number", "null", "string", "array", "object"):
            self.assertIn(f"$[]:{kind}", result.paths)
        self.assertIn("$[].x:number", result.paths)
        self.assertEqual(len(result.paths), len(set(result.paths)))

    def test_object_and_array_order_do_not_change_untruncated_shape(self):
        first = describe({"players": [{"x": 1}, {"y": 2}], "type": "synthetic"})
        second = describe({"type": "different", "players": [{"y": 8}, {"x": 9}]})
        self.assertEqual(first, second)

    def test_embedded_json_is_decoded_only_in_reviewed_container_fields(self):
        result = describe({
            "content": json.dumps({"players": [{"name": "HiddenSyntheticValue"}]}),
            "name": '{"id":999}', "unknownContainer": '{"x":888}',
        })
        self.assertIn("$.content:string", result.paths)
        self.assertIn("$.content<json>.players[].name:string", result.paths)
        self.assertNotIn("$.name<json>.id:number", result.paths)
        self.assertNotIn("$.{*}<json>.x:number", result.paths)
        self.assertNotIn("HiddenSyntheticValue", repr(result))

    def test_bad_embedded_json_is_flagged_without_values_or_partial_promotion(self):
        result = describe({"content": '{"players":[{}]}, synthetic private tail'})
        self.assertEqual(result.flags, ("embedded_invalid",))
        self.assertFalse(result.truncated)
        self.assertEqual(result.paths, ("$.content:string", "$:object"))
        self.assertNotIn("private tail", repr(result))

    def test_invalid_roots_are_rejected_whole_with_static_errors(self):
        samples = (
            (b'prefix {"players":[]}', "invalid_json"),
            (b'{"outer":{"id":1}', "invalid_json"),
            (b'{} {}', "invalid_json"),
            (b'{"id":1,"id":2}', "invalid_json"),
            (b'{"value":NaN}', "invalid_json"),
            (b'{"value":Infinity}', "invalid_json"),
            (b'{"value":1e9999}', "invalid_json"),
            (b'{"value":"\xff"}', "invalid_utf8"),
            (b'123', "root_type"), (b'"synthetic secret"', "root_type"),
        )
        for body, error in samples:
            with self.subTest(error=error):
                result = describe_json_body(body)
                self.assertEqual(result.error, error)
                self.assertEqual(result.paths, ())
                self.assertNotIn("synthetic secret", repr(result))
        self.assertEqual(describe_json_body("secret").error, "body_type")

    def test_escaped_quotes_and_brackets_in_strings_do_not_consume_depth(self):
        result = describe({"name": '"[{{{{[[\\ synthetic ]}}"'}, max_depth=1)
        self.assertIsNone(result.error)
        self.assertFalse(result.truncated)
        self.assertIn("$.name:string", result.paths)

    def test_byte_and_depth_limits_reject_before_loading(self):
        self.assertIsNone(describe_json_body(b'{}', limits=ShapeLimits(max_body_bytes=2)).error)
        result = describe_json_body(b' {}', limits=ShapeLimits(max_body_bytes=2))
        self.assertEqual(result.error, "body_limit")
        self.assertTrue(result.truncated)
        result = describe_json_body(b'[' * 65 + b']' * 65)
        self.assertEqual(result.error, "depth_limit")
        self.assertTrue(result.truncated)
        self.assertEqual(result.paths, ())

    def test_path_budget_is_exact_without_append_overflow(self):
        exact = describe({"id": 1}, max_paths=2)
        self.assertFalse(exact.truncated)
        result = describe({"id": 1, "x": 2}, max_paths=2)
        self.assertEqual(len(result.paths), 2)
        self.assertTrue(result.truncated)
        self.assertIn("path_limit", result.flags)

    def test_node_object_and_array_budgets_are_explicit(self):
        cases = (
            ({"id": 1, "x": 2}, {"max_nodes": 2}, "node_limit"),
            ({"id": 1, "x": 2}, {"max_object_items": 1}, "object_limit"),
            ([1, {"y": 2}], {"max_array_items": 1}, "array_limit"),
        )
        for value, limits, flag in cases:
            with self.subTest(flag=flag):
                result = describe(value, **limits)
                self.assertTrue(result.truncated)
                self.assertIn(flag, result.flags)
                self.assertIsNone(result.error)
        self.assertFalse(describe([1], max_array_items=1).truncated)

    def test_embedded_json_shares_document_byte_node_and_depth_budgets(self):
        data = {"content": '{"data":"{}"}'}
        result = describe(data, max_embedded_documents=1)
        self.assertTrue(result.truncated)
        self.assertIn("embedded_limit", result.flags)
        self.assertNotIn("$.content<json>.data<json>:object", result.paths)
        result = describe({"content": "{}"}, max_embedded_bytes=1)
        self.assertIn("embedded_limit", result.flags)
        result = describe({"content": '{"id":1}'}, max_nodes=3)
        self.assertIn("node_limit", result.flags)
        result = describe(data, max_depth=2)
        self.assertIn("depth_limit", result.flags)
        self.assertTrue(result.truncated)

    def test_empty_embedded_containers_at_depth_limit_are_not_truncated(self):
        for content, kind in (("{}", "object"), ("[]", "array")):
            with self.subTest(kind=kind):
                result = describe({"content": content}, max_depth=2)
                self.assertIsNone(result.error)
                self.assertFalse(result.truncated)
                self.assertEqual(result.flags, ())
                self.assertIn(f"$.content<json>:{kind}", result.paths)
        for content in ('{"id":1}', "[1]"):
            with self.subTest(content=content):
                result = describe({"content": content}, max_depth=2)
                self.assertTrue(result.truncated)
                self.assertIn("depth_limit", result.flags)

    def test_invalid_limit_configuration_is_rejected(self):
        for field in fields(ShapeLimits):
            for value in (0, -1, True, 1.5, "5"):
                with self.subTest(field=field.name, value=value):
                    with self.assertRaisesRegex(ValueError, "positive integers"):
                        ShapeLimits(**{field.name: value})
        with self.assertRaisesRegex(ValueError, "must not exceed 64"):
            ShapeLimits(max_depth=65)


class ShapeCatalogTests(unittest.TestCase):
    def test_dedup_uses_only_canonical_shape_and_counts_repeats(self):
        catalog = ShapeCatalog()
        first = catalog.observe(b'{"players":{"111":{"id":123}}}')
        second = catalog.observe(b'{"players":{"222":{"id":456}}}')
        self.assertEqual(first, second)
        self.assertEqual(len(catalog.observations), 1)
        self.assertEqual(catalog.observations[0].occurrences, 2)
        self.assertEqual(catalog.accepted, 2)
        self.assertNotIn("111", repr(catalog.observations))
        self.assertNotIn("456", repr(catalog.__dict__))

    def test_lru_evicts_oldest_form_and_invalid_input_keeps_valid_forms(self):
        catalog = ShapeCatalog(2)
        first = catalog.observe(b'{"id":1}')
        catalog.observe(b'{"name":"Synthetic"}')
        catalog.observe(b'{"id":2}')
        last = catalog.observe(b'{"x":3}')
        self.assertEqual(tuple(item.shape for item in catalog.observations), (first, last))
        self.assertEqual(catalog.evicted, 1)
        before = catalog.observations
        bad = catalog.observe(b'{"private":"SyntheticSecret"')
        self.assertEqual(bad.error, "invalid_json")
        self.assertEqual(catalog.observations, before)
        self.assertEqual(catalog.rejected, 1)
        self.assertNotIn("SyntheticSecret", repr(catalog.__dict__))
        catalog.clear()
        self.assertEqual(catalog.observations, ())
        self.assertEqual((catalog.accepted, catalog.rejected, catalog.evicted), (0, 0, 0))

    def test_truncation_is_part_of_identity_and_catalog_limits_are_validated(self):
        catalog = ShapeCatalog(limits=ShapeLimits(max_array_items=1))
        catalog.observe(b'[1]')
        catalog.observe(b'[1,2]')
        self.assertEqual(len(catalog.observations), 2)
        for size in (0, -1, 257, True, 1.5):
            with self.subTest(size=size):
                with self.assertRaisesRegex(ValueError, "between 1 and 256"):
                    ShapeCatalog(size)
