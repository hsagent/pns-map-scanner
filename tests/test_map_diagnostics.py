from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, fields
import json
import unittest
from unittest.mock import patch

from pns_map_scanner.framing import CandidateRoute
from pns_map_scanner.map_diagnostics import MapDiagnostic, describe_map_diagnostic
from pns_map_scanner.schema import ShapeLimits
from pns_map_scanner.verification import CityReference


_NAME = "Synthetic Éclair 城 🌍"
_PLAYER_ID = 876543210987
_MISSING = object()


def reference(**changes) -> CityReference:
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def entry(*, outer=None, inner=None) -> dict:
    value = {
        "x": 123, "y": 456, "elemType": 2, "elemId": _PLAYER_ID,
        "content": {
            "serverId": 17, "cityLevel": 22, "playerName": _NAME,
            "playerId": _PLAYER_ID,
        },
    }
    if outer:
        value.update(outer)
    if inner:
        value["content"].update(inner)
    return value


def body(*entries, root=None) -> bytes:
    value = {"result": 0, "mapType": 0, "mapId": 41, "sid": 17,
             "content": list(entries)}
    if root:
        value.update(root)
    return encode(value)


def encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def describe(payload=None, ref=_MISSING, route=(19, 5), **options) -> MapDiagnostic:
    return describe_map_diagnostic(
        CandidateRoute(*route), body(entry()) if payload is None else payload,
        reference() if ref is _MISSING else ref, **options,
    )


class MapDiagnosticTests(unittest.TestCase):
    def assert_unconfirmed(self, result):
        self.assertEqual(result.handler_success, "unconfirmed")
        self.assertEqual(result.context_authority, "unconfirmed")

    def test_exact_archive_routes_are_candidates_only(self):
        for route, kind in (((19, 4), "worldmap_enter"),
                            ((19, 5), "worldmap_move"),
                            ((801, 1), "map_enter"),
                            ((801, 2), "map_move")):
            with self.subTest(route=route):
                result = describe(route=route)
                self.assertEqual(result.route_kind, kind)
                self.assertEqual(result.status, "unique_name_xy")
                self.assertEqual(result.context_status,
                                 "missing_context" if kind.endswith("_move") else "unconfirmed")
                self.assert_unconfirmed(result)

    def test_unrelated_route_never_parses_or_validates_body(self):
        for route in ((0, 0), (18, 5), (19, 1), (801, 5), (802, 2)):
            with self.subTest(route=route), patch(
                    "pns_map_scanner.map_diagnostics._load", side_effect=AssertionError):
                result = describe(payload=object(), route=route)
                self.assertEqual(result, MapDiagnostic())
                self.assertEqual(result.result_check, "not_checked")
                self.assert_unconfirmed(result)

    def test_complete_same_entry_checks_do_not_establish_identity(self):
        result = describe()
        self.assertEqual(result.status, "unique_name_xy")
        self.assertEqual(result.matching_entries, 1)
        self.assertIsNone(result.error)
        self.assertFalse(result.truncated)
        self.assertEqual(result.city_level_check, "match")
        self.assertEqual(result.elem_type_check, "castle_candidate")
        self.assertEqual(result.elem_id_check, "positive_integer")
        self.assertEqual(result.player_id_check, "match")
        self.assertEqual(result.inner_server_check, "match")
        self.assertEqual(result.root_sid_check, "match")
        self.assertEqual(result.result_check, "zero_success")
        self.assertEqual(result.map_type_check, "world_map_candidate")
        self.assertEqual(result.root_map_id_check, "integer_unclassified")
        self.assert_unconfirmed(result)

    def test_result_contains_only_static_labels_and_counts(self):
        result = describe(body(entry(inner={"unknown": "Synthetic hidden value"})))
        serialized = json.dumps(asdict(result), ensure_ascii=False)
        for private in (_NAME, str(_PLAYER_ID), "Synthetic hidden value", "123", "456"):
            self.assertNotIn(private, serialized)
            self.assertNotIn(private, repr(result))
        for field in fields(result):
            self.assertIsInstance(getattr(result, field.name), (str, int, type(None)))
        with self.assertRaises(FrozenInstanceError):
            result.status = "changed"
        self.assertFalse(hasattr(result, "__dict__"))
        for authority in ("handler_success", "context_authority"):
            with self.subTest(authority=authority), self.assertRaises(TypeError):
                MapDiagnostic(**{authority: "confirmed"})

    def test_no_reference_still_reports_root_type_diagnostics(self):
        result = describe(ref=None)
        self.assertEqual(result.status, "no_reference")
        self.assertEqual(result.matching_entries, 0)
        for field in ("city_level_check", "elem_type_check", "elem_id_check",
                      "player_id_check", "inner_server_check", "root_sid_check"):
            self.assertEqual(getattr(result, field), "no_reference")
        self.assertEqual(result.result_check, "zero_success")
        self.assertEqual(result.map_type_check, "world_map_candidate")
        self.assertEqual(result.root_map_id_check, "integer_unclassified")
        self.assert_unconfirmed(result)

    def test_nameless_reference_does_not_select_by_coordinates(self):
        result = describe(ref=reference(player_name=None))
        self.assertEqual(result.status, "no_reference")
        self.assertEqual(result.matching_entries, 0)
        self.assertEqual(result.city_level_check, "no_reference")
        self.assertEqual(result.root_sid_check, "match")

    def test_result_matches_fly_error_code_predicate_and_map_id_stays_unclassified(self):
        result_cases = (
            (0, "zero_success"),
            (-1, "negative_error"),
            (-27, "negative_error"),
            (-55, "negative_error"),
            (-10002, "negative_error"),
            (-10003, "negative_error"),
            (-(1 << 31), "negative_error"),
            (1, "positive_nonzero"),
            (42, "positive_nonzero"),
            ((1 << 31) - 1, "positive_nonzero"),
            (1 << 31, "out_of_range"),
            (-(1 << 31) - 1, "out_of_range"),
            (1 << 80, "out_of_range"),
        )
        for value, expected in result_cases:
            with self.subTest(field="result", value=value):
                result = describe(body(entry(), root={"result": value}))
                self.assertEqual(result.result_check, expected)
                self.assert_unconfirmed(result)
        for value in (0, -10003, 42, 1 << 80):
            with self.subTest(field="mapId", value=value):
                result = describe(body(entry(), root={"mapId": value}))
                self.assertEqual(result.root_map_id_check, "integer_unclassified")
                self.assert_unconfirmed(result)
        for field, output in (("result", "result_check"), ("mapId", "root_map_id_check")):
            for value in (False, True, 0.0, "0", None, [], {}):
                with self.subTest(field=field, kind=type(value).__name__):
                    result = describe(body(entry(), root={field: value}))
                    self.assertEqual(getattr(result, output), "invalid_type")
                    self.assert_unconfirmed(result)
            result = describe(encode({"content": [entry()]}))
            self.assertEqual(getattr(result, output), "absent")

    def test_map_type_zero_is_candidate_not_success(self):
        cases = ((0, "world_map_candidate"), (1, "other_integer"),
                 (-1, "other_integer"), (False, "invalid_type"),
                 (0.0, "invalid_type"), ("0", "invalid_type"), (None, "invalid_type"))
        for value, expected in cases:
            with self.subTest(kind=type(value).__name__, expected=expected):
                result = describe(body(entry(), root={"mapType": value}))
                self.assertEqual(result.map_type_check, expected)
                self.assert_unconfirmed(result)
        self.assertEqual(describe(encode({"content": []})).map_type_check, "absent")

    def test_root_sid_is_independent_even_without_a_match(self):
        item = entry(inner={"playerName": "Different synthetic"})
        result = describe(body(item, root={"sid": 18}))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.root_sid_check, "mismatch")
        self.assertEqual(result.inner_server_check, "not_checked")
        self.assertEqual(describe(encode({"content": []})).root_sid_check, "absent")
        for value, expected in ((False, "invalid_type"), (17.0, "invalid_type"),
                                ("17", "invalid_type"), (0, "out_of_range"),
                                (1 << 31, "out_of_range")):
            with self.subTest(kind=type(value).__name__, expected=expected):
                self.assertEqual(describe(body(root={"sid": value})).root_sid_check, expected)

    def test_duplicate_name_xy_counts_before_level_or_element_filtering(self):
        for second in (entry(), entry(inner={"cityLevel": 99}),
                       entry(outer={"elemType": 99}),
                       entry(outer={"elemType": False}, inner={"cityLevel": None})):
            with self.subTest(second_level_type=type(second["content"]["cityLevel"]).__name__):
                result = describe(body(entry(), second))
                self.assertEqual(result.status, "ambiguous_match")
                self.assertEqual(result.matching_entries, 2)
                self.assertEqual(result.city_level_check, "not_checked")
                self.assertEqual(result.elem_type_check, "not_checked")
                self.assertEqual(result.player_id_check, "not_checked")

    def test_partial_fields_in_different_entries_never_combine(self):
        items = [entry(outer={"x": 999}),
                 entry(outer={"y": 999}),
                 entry(inner={"playerName": "Different synthetic"})]
        result = describe(body(*items))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.matching_entries, 0)
        self.assertEqual(result.elem_id_check, "not_checked")

    def test_name_and_outer_coordinates_are_exact(self):
        for change in ({"playerName": _NAME.lower()}, {"playerName": _NAME + " "},
                       {"playerName": "Synthetic E\u0301clair 城 🌍"}):
            self.assertEqual(describe(body(entry(inner=change))).status, "no_match")
        for field in ("x", "y"):
            for value in (0, 999, (1 << 31) - 1):
                with self.subTest(field=field, kind=type(value).__name__):
                    self.assertEqual(describe(body(entry(outer={field: value}))).status, "no_match")
            for value in (True, 123.0, "123", None, -1, 1 << 31):
                with self.subTest(field=field, kind=type(value).__name__):
                    result = describe(body(entry(outer={field: value})))
                    self.assertEqual(result.status, "incomplete")
                    self.assertEqual(result.error, "entry_type")
                    self.assertTrue(result.truncated)

    def test_zero_coordinates_can_match_without_truthiness_fallback(self):
        result = describe(body(entry(outer={"x": 0, "y": 0})), ref=reference(x=0, y=0))
        self.assertEqual(result.status, "unique_name_xy")

    def test_selected_level_and_server_are_separate_strict_checks(self):
        for source, output, expected_value in (("cityLevel", "city_level_check", 22),
                                               ("serverId", "inner_server_check", 17)):
            for value, expected in ((expected_value + 1, "mismatch"),
                                    (True, "invalid_type"), (float(expected_value), "invalid_type"),
                                    (str(expected_value), "invalid_type"), (None, "invalid_type"),
                                    (0, "out_of_range"), (-1, "out_of_range"),
                                    (1 << 31, "out_of_range")):
                with self.subTest(field=source, kind=type(value).__name__, expected=expected):
                    result = describe(body(entry(inner={source: value})))
                    self.assertEqual(result.status, "unique_name_xy")
                    self.assertEqual(getattr(result, output), expected)
                    self.assertEqual(result.root_sid_check, "match")
            item = entry()
            del item["content"][source]
            result = describe(body(item))
            self.assertEqual(result.status, "unique_name_xy")
            self.assertEqual(getattr(result, output), "absent")

    def test_root_sid_never_supplies_missing_inner_server_id(self):
        item = entry()
        del item["content"]["serverId"]
        result = describe(body(item))
        self.assertEqual(result.inner_server_check, "absent")
        self.assertEqual(result.root_sid_check, "match")

    def test_element_type_is_strict_integer_candidate(self):
        for value, expected in ((2, "castle_candidate"), (0, "other_integer"),
                                (-1, "other_integer"), (3, "other_integer"),
                                (True, "invalid_type"), (2.0, "invalid_type"),
                                ("2", "invalid_type"), (None, "invalid_type")):
            with self.subTest(kind=type(value).__name__, expected=expected):
                result = describe(body(entry(outer={"elemType": value})))
                self.assertEqual(result.status, "unique_name_xy")
                self.assertEqual(result.elem_type_check, expected)
        item = entry()
        del item["elemType"]
        self.assertEqual(describe(body(item)).elem_type_check, "absent")

    def test_outer_and_inner_ids_are_bounded_and_never_fall_back(self):
        for value, expected in ((1, "positive_integer"), ((1 << 63) - 1, "positive_integer"),
                                (True, "invalid_type"), (1.0, "invalid_type"),
                                ("1", "invalid_type"), (None, "invalid_type"),
                                (0, "out_of_range"), (-1, "out_of_range"),
                                (1 << 63, "out_of_range")):
            with self.subTest(kind=type(value).__name__, expected=expected):
                result = describe(body(entry(outer={"elemId": value})))
                self.assertEqual(result.elem_id_check, expected)
                self.assertEqual(result.player_id_check,
                                 "mismatch" if expected == "positive_integer" else "elem_id_unavailable")
                inner = describe(body(entry(inner={"playerId": value})))
                self.assertEqual(inner.player_id_check,
                                 "mismatch" if expected == "positive_integer" else expected)
        item = entry()
        del item["elemId"]
        result = describe(body(item))
        self.assertEqual(result.elem_id_check, "absent")
        self.assertEqual(result.player_id_check, "elem_id_unavailable")
        item = entry()
        del item["content"]["playerId"]
        result = describe(body(item))
        self.assertEqual(result.elem_id_check, "positive_integer")
        self.assertEqual(result.player_id_check, "absent")

    def test_id_equality_belongs_to_selected_entry_only(self):
        first = entry(inner={"playerId": 987654321})
        second = entry(outer={"x": 999, "elemId": 987654321},
                       inner={"playerId": _PLAYER_ID})
        result = describe(body(first, second))
        self.assertEqual(result.status, "unique_name_xy")
        self.assertEqual(result.player_id_check, "mismatch")

    def test_malformed_sibling_prevents_unique_result(self):
        malformed = [None, 3, [], "synthetic", {}, {"content": []},
                     entry(outer={"x": None}), entry(inner={"playerName": 123})]
        missing_xy = entry()
        del missing_xy["y"]
        malformed.append(missing_xy)
        for sibling in malformed:
            for items in ((entry(), sibling), (sibling, entry())):
                with self.subTest(kind=type(sibling).__name__):
                    result = describe(body(*items))
                    self.assertEqual(result.status, "incomplete")
                    self.assertEqual(result.error, "entry_type")
                    self.assertTrue(result.truncated)
                    self.assertEqual(result.matching_entries, 1)
                    self.assertEqual(result.player_id_check, "not_checked")

    def test_non_city_record_with_valid_outer_xy_does_not_match(self):
        result = describe(body(entry(), {"x": 1, "y": 2, "content": {"level": 4}}))
        self.assertEqual(result.status, "unique_name_xy")
        self.assertEqual(result.matching_entries, 1)

    def test_nested_and_embedded_records_are_not_searched(self):
        for payload in (body(root={"unknown": {"content": [entry()]}}),
                        body(root={"unknown": [entry()]}),
                        body(root={"unknown": encode({"content": [entry()]}).decode()}),
                        body(entry(inner={"playerName": "Different synthetic",
                                          "unknown": entry()}))):
            result = describe(payload)
            self.assertEqual(result.status, "no_match")
            self.assertEqual(result.matching_entries, 0)
        nested_xy = entry(outer={"x": 999, "y": 999},
                          inner={"x": 123, "y": 456, "coords": [{"x": 123, "y": 456}]})
        self.assertEqual(describe(body(nested_xy)).status, "no_match")

    def test_invalid_json_and_root_shapes_have_static_errors(self):
        cases = (("not bytes", "invalid_json", "body_type"),
                 (bytearray(b"{}"), "invalid_json", "body_type"),
                 (b"\xff", "invalid_json", "invalid_utf8"),
                 (b"{", "invalid_json", "invalid_json"),
                 (b'{"content":[],"content":[]}', "invalid_json", "invalid_json"),
                 (b'{"content":[],"result":NaN}', "invalid_json", "invalid_json"),
                 (b'{"content":[],"result":Infinity}', "invalid_json", "invalid_json"),
                 (b'{"content":[],"result":1e9999}', "invalid_json", "invalid_json"),
                 (b"[]", "invalid_shape", "root_type"),
                 (b"null", "invalid_shape", "root_type"),
                 (b"3", "invalid_shape", "root_type"),
                 (b"{}", "invalid_shape", "content_type"),
                 (b'{"content":{}}', "invalid_shape", "content_type"),
                 (b'{"content":"[]"}', "invalid_shape", "content_type"))
        for payload, status, error in cases:
            with self.subTest(status=status, error=error, kind=type(payload).__name__):
                result = describe(payload)
                self.assertEqual((result.status, result.error), (status, error))
                self.assertEqual(result.matching_entries, 0)
                self.assert_unconfirmed(result)

    def test_body_and_depth_limits_prevent_partial_selection(self):
        payload = body(entry())
        self.assertEqual(describe(payload, limits=ShapeLimits(max_body_bytes=len(payload))).status,
                         "unique_name_xy")
        limited = describe(payload, limits=ShapeLimits(max_body_bytes=len(payload) - 1))
        self.assertEqual((limited.status, limited.error, limited.truncated),
                         ("incomplete", "body_limit", True))
        self.assertEqual(describe(payload, limits=ShapeLimits(max_depth=4)).status, "unique_name_xy")
        limited = describe(payload, limits=ShapeLimits(max_depth=3))
        self.assertEqual((limited.status, limited.error, limited.truncated),
                         ("incomplete", "depth_limit", True))
        quoted = body(entry(inner={"unknown": '[{\"x\":\"}\\\"[\"}]'}))
        self.assertEqual(describe(quoted, limits=ShapeLimits(max_depth=4)).status, "unique_name_xy")

    def test_array_budget_covers_all_records_before_unique_selection(self):
        exact = describe(body(entry()), limits=ShapeLimits(max_array_items=1))
        self.assertEqual(exact.status, "unique_name_xy")
        for items in ((entry(), entry()), (entry(outer={"x": 99}), entry())):
            result = describe(body(*items), limits=ShapeLimits(max_array_items=1))
            self.assertEqual((result.status, result.error), ("incomplete", "array_limit"))
            self.assertEqual(result.matching_entries, 0)
            self.assertEqual(result.elem_id_check, "not_checked")

    def test_unknown_subtrees_share_object_array_and_node_budgets(self):
        cases = (({"a": list(range(3))}, ShapeLimits(max_array_items=2), "array_limit"),
                 ({"a": {str(i): 0 for i in range(6)}}, ShapeLimits(max_object_items=5), "object_limit"),
                 ({"a": list(range(8))}, ShapeLimits(max_nodes=20), "node_limit"))
        for unknown, limits, error in cases:
            for root in ({"unknown": unknown}, {"unknown": unknown, "content": [entry()]}):
                with self.subTest(error=error):
                    result = describe(body(entry(), root=root), limits=limits)
                    self.assertEqual((result.status, result.error, result.truncated),
                                     ("incomplete", error, True))
                    self.assertEqual(result.matching_entries, 0)

    def test_exact_node_and_object_limits_are_inclusive(self):
        # Root + content array + entry + its three scalar fields + content object
        # + its four scalars = eleven nodes.
        item = entry()
        del item["elemType"]
        payload = encode({"content": [item]})
        exact = describe(payload, limits=ShapeLimits(max_nodes=11, max_object_items=4))
        self.assertEqual(exact.status, "unique_name_xy")
        result = describe(payload, limits=ShapeLimits(max_nodes=10, max_object_items=4))
        self.assertEqual((result.status, result.error), ("incomplete", "node_limit"))
        result = describe(payload, limits=ShapeLimits(max_object_items=3))
        self.assertEqual((result.status, result.error), ("incomplete", "object_limit"))

    def test_embedded_string_does_not_consume_decoded_document_budget(self):
        payload = body(entry(inner={"data": encode({"content": [entry()] * 5}).decode()}))
        result = describe(payload, limits=ShapeLimits(max_embedded_documents=1, max_embedded_bytes=1))
        self.assertEqual(result.status, "unique_name_xy")
        self.assertFalse(result.truncated)

    def test_calls_are_pure_and_cannot_establish_context_for_later_move(self):
        item = entry()
        original = deepcopy(item)
        ref = reference()
        first = describe(body(item), ref=ref, route=(19, 4))
        second = describe(body(item, root={"sid": None}), ref=ref, route=(19, 5))
        third = describe(body(item), ref=ref, route=(19, 4))
        self.assertEqual(item, original)
        self.assertEqual(first, third)
        self.assertEqual(second.context_status, "missing_context")
        self.assertEqual(second.root_sid_check, "invalid_type")
        self.assertEqual(second.inner_server_check, "match")
        for result in (first, second, third):
            self.assert_unconfirmed(result)

    def test_invalid_api_types_fail_with_static_messages(self):
        for route, ref, limits in ((None, reference(), ShapeLimits()),
                                   (CandidateRoute(19, 5), {}, ShapeLimits()),
                                   (CandidateRoute(19, 5), reference(), {})):
            with self.subTest(route_type=type(route).__name__, ref_type=type(ref).__name__):
                with self.assertRaises(ValueError) as caught:
                    describe_map_diagnostic(route, body(entry()), ref, limits=limits)
                self.assertNotIn(_NAME, str(caught.exception))
                self.assertNotIn(str(_PLAYER_ID), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
