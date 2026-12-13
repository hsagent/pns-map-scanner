from __future__ import annotations

from dataclasses import FrozenInstanceError, asdict
import json
import unittest
from unittest.mock import patch

from pns_map_scanner import verification
from pns_map_scanner.verification import (
    CityReference, CityVerification, CityVerificationSession,
    FlatSiblingCorrespondence, verify_city_body,
)


_NAME = "Synthetic Élan 城 🌍"
_FIELDS = ("id", "playerId", "userId", "uid", "serverId", "regionId", "kingdomId")
_KINDS = {"absent", "null", "boolean", "number", "string", "object", "array"}


def _reference(**changes) -> CityReference:
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def _flat(**changes) -> dict:
    entry = dict(playerName=_NAME, x=123, y=456)
    entry.update(changes)
    return entry


def _city(**changes) -> dict:
    content = dict(playerName=_NAME, cityLevel=22)
    content.update(changes)
    return dict(x=123, y=456, content=content)


def _body(root) -> bytes:
    return json.dumps(root, ensure_ascii=False).encode("utf-8")


def _verify(root, *, reference=None):
    return verify_city_body(_body(root), reference or _reference())


class FlatSiblingCorrespondenceTests(unittest.TestCase):
    def assertStaticProfile(self, profile):
        self.assertIsInstance(profile, tuple)
        self.assertEqual(len(profile), len(_FIELDS))
        fields = dict(label.split(":", 1) for label in profile)
        self.assertEqual(set(fields), set(_FIELDS))
        self.assertTrue(set(fields.values()) <= _KINDS)
        return fields

    def test_default_result_is_frozen_slotted_and_unavailable(self):
        result = FlatSiblingCorrespondence()
        self.assertEqual(asdict(result), dict(status="unavailable", matching_entries=0,
                                             city_level_check="unconfirmed", identity_profile=()))
        self.assertEqual(CityVerification("no_match").flat_correspondence, result)
        self.assertFalse(hasattr(result, "__dict__"))
        with self.assertRaises(FrozenInstanceError):
            result.status = "unique_name_xy"

    def test_flat_match_without_level_does_not_require_city_array(self):
        result = _verify({"PrivateSyntheticArray": [_flat(playerId=987654321)]})
        self.assertEqual(result.status, "invalid_shape")
        self.assertEqual(result.error, "content_type")
        self.assertEqual(result.correspondence.status, "unavailable")
        flat = result.flat_correspondence
        self.assertEqual(flat.status, "unique_name_xy")
        self.assertEqual(flat.matching_entries, 1)
        self.assertEqual(flat.city_level_check, "absent")
        profile = self.assertStaticProfile(flat.identity_profile)
        self.assertEqual(profile["playerId"], "number")
        self.assertEqual(profile["serverId"], "absent")

    def test_matching_level_remains_weaker_than_city_verification(self):
        result = _verify({"content": [], "players": [_flat(cityLevel=22, serverId=17)]})
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.correspondence.status, "no_match")
        self.assertEqual(result.flat_correspondence.status, "unique_name_xy")
        self.assertEqual(result.flat_correspondence.city_level_check, "match")
        self.assertStaticProfile(result.flat_correspondence.identity_profile)

    def test_each_conflicting_level_suppresses_profile(self):
        for value, expected in ((23, "mismatch"), (None, "invalid_type"),
                                (True, "invalid_type"), ("22", "invalid_type"),
                                (22.0, "invalid_type"), (0, "out_of_range"),
                                (-1, "out_of_range"), (1 << 31, "out_of_range")):
            with self.subTest(kind=expected, value_type=type(value).__name__):
                flat = _verify({"players": [_flat(cityLevel=value)]}).flat_correspondence
                self.assertEqual(flat.status, "level_conflict")
                self.assertEqual(flat.matching_entries, 1)
                self.assertEqual(flat.city_level_check, expected)
                self.assertEqual(flat.identity_profile, ())

    def test_missing_name_request_never_scans_or_profiles(self):
        root = {f"PrivateSyntheticKey{index}": [] for index in range(129)}
        root["players"] = [_flat()] * 65
        flat = _verify(root, reference=_reference(player_name=None)).flat_correspondence
        self.assertEqual(flat, FlatSiblingCorrespondence("not_requested"))

    def test_exact_name_and_direct_integer_coordinates_are_required(self):
        entries = []
        for changes in ({"playerName": _NAME.casefold()}, {"playerName": _NAME + " "},
                        {"playerName": "Synthetic Other"}, {"playerName": None},
                        {"x": "123"}, {"x": 123.0}, {"x": True}, {"x": -1},
                        {"x": 1 << 31}, {"x": 456, "y": 123}, {"y": None},
                        {"y": 457}):
            entries.append(_flat(**changes))
        entries.extend(({"playerName": _NAME, "coords": [{"x": 123, "y": 456}]},
                        {"x": 123, "y": 456}))
        flat = _verify({"players": entries}).flat_correspondence
        self.assertEqual(flat, FlatSiblingCorrespondence("no_match"))

    def test_split_fields_across_entries_or_arrays_never_form_match(self):
        flat = _verify({"first": [{"playerName": _NAME, "x": 123}],
                        "second": [{"y": 456, "playerId": 987654321}]}).flat_correspondence
        self.assertEqual(flat, FlatSiblingCorrespondence("no_match"))

    def test_only_direct_root_array_flat_elements_are_considered(self):
        roots = (
            {"players": _flat(playerId=987654321)},
            {"players": {"items": [_flat(playerId=987654321)]}},
            {"players": [[_flat(playerId=987654321)]]},
            {"players": [{"content": _flat(playerId=987654321)}]},
            {"players": [_body(_flat()).decode()]},
            {"content": [_flat(playerId=987654321)]},
        )
        for root in roots:
            with self.subTest(root_kind=type(next(iter(root.values()))).__name__):
                self.assertEqual(_verify(root).flat_correspondence,
                                 FlatSiblingCorrespondence("no_match"))

    def test_non_dict_elements_are_skipped_but_flat_match_is_preserved(self):
        flat = _verify({"players": [None, 123, True, "SyntheticSecret", [], _flat()]}).flat_correspondence
        self.assertEqual(flat.status, "unique_name_xy")
        self.assertStaticProfile(flat.identity_profile)

    def test_duplicate_flat_matches_are_globally_ambiguous_before_level_checks(self):
        roots = (
            {"players": [_flat(), _flat(cityLevel=23)]},
            {"first": [_flat(cityLevel=22)], "second": [_flat(cityLevel=23)]},
            {"first": [_flat(playerId=987654321)], "second": [_flat(playerId=987654321)]},
        )
        for root in roots:
            with self.subTest(array_count=len(root)):
                flat = _verify(root).flat_correspondence
                self.assertEqual(flat, FlatSiblingCorrespondence("ambiguous_match", 2))

    def test_root_and_array_order_do_not_change_complete_or_incomplete_results(self):
        roots = (
            {"first": [_flat(x=999), _flat()], "second": [None]},
            {"first": [_flat()], "second": [_flat(cityLevel=23)]},
            {"first": [_flat()], "second": [None] * 65},
        )
        for root in roots:
            reversed_root = {key: list(reversed(value))
                             for key, value in reversed(tuple(root.items()))}
            self.assertEqual(_verify(root).flat_correspondence,
                             _verify(reversed_root).flat_correspondence)

    def test_profile_uses_only_types_of_the_one_selected_flat_entry(self):
        values = (101, None, True, 2.5, "SyntheticRegion", {}, [])
        selected = _flat(**dict(zip(_FIELDS, values)))
        selected["content"] = dict.fromkeys(_FIELDS, "SyntheticNestedIdentity")
        neighbor = _flat(x=999, **dict.fromkeys(_FIELDS, ["SyntheticNeighbor"]))
        flat = _verify({"players": [neighbor, selected]}).flat_correspondence
        profile = self.assertStaticProfile(flat.identity_profile)
        self.assertEqual(tuple(profile[field] for field in _FIELDS),
                         ("number", "null", "boolean", "number", "string", "object", "array"))
        self.assertNotIn("positive_integer", repr(flat))

    def test_identity_profile_accepts_all_simple_types_without_id_validation(self):
        cases = ((None, "null"), (True, "boolean"), (0, "number"),
                 (-1, "number"), (1 << 63, "number"), (1.5, "number"),
                 ("987654321", "string"), ({"PrivateSyntheticKey": 1}, "object"),
                 (["PrivateSyntheticValue"], "array"))
        for value, kind in cases:
            with self.subTest(kind=kind):
                flat = _verify({"players": [_flat(**dict.fromkeys(_FIELDS, value))]}).flat_correspondence
                self.assertEqual(set(self.assertStaticProfile(flat.identity_profile).values()), {kind})

    def test_root_item_budget_is_inclusive_and_excess_suppresses_profile(self):
        root = {"players": [_flat()]}
        root.update({f"PrivateSyntheticKey{index}": None for index in range(127)})
        self.assertEqual(_verify(root).flat_correspondence.status, "unique_name_xy")
        root["PrivateSyntheticExtra"] = None
        self.assertEqual(_verify(root).flat_correspondence, FlatSiblingCorrespondence("incomplete"))

    def test_per_array_budget_counts_non_dict_elements_and_checks_every_array(self):
        root = {"players": [None] * 63 + [_flat()]}
        self.assertEqual(_verify(root).flat_correspondence.status, "unique_name_xy")
        root["PrivateSyntheticArray"] = [None] * 65
        self.assertEqual(_verify(root).flat_correspondence, FlatSiblingCorrespondence("incomplete"))
        self.assertEqual(_verify({"players": [_flat()] + [None] * 64}).flat_correspondence,
                         FlatSiblingCorrespondence("incomplete"))

    def test_total_element_budget_is_inclusive_across_all_sibling_arrays(self):
        root = {f"PrivateSyntheticArray{index}": [None] * 64 for index in range(64)}
        root["PrivateSyntheticArray0"][0] = _flat()
        self.assertEqual(_verify(root).flat_correspondence.status, "unique_name_xy")
        root["PrivateSyntheticExtra"] = [None]
        self.assertEqual(_verify(root).flat_correspondence, FlatSiblingCorrespondence("incomplete"))

    def test_content_array_is_excluded_from_flat_scan_and_element_budget(self):
        root = {"content": [_flat()] * 65, "players": [_flat()]}
        result = _verify(root)
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.flat_correspondence.status, "unique_name_xy")
        self.assertEqual(result.flat_correspondence.matching_entries, 1)

    def test_invalid_body_root_and_json_limits_never_reach_flat_scan(self):
        samples = (b"invalid", b"[]", b"null", b"\xff",
                   b'{"players":[],"players":[]}',
                   b'{"players":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
                   b'{"players":[],"padding":' + b"[" * 33 + b"]" * 33 + b"}")
        for body in samples:
            with self.subTest(body_size=len(body)):
                with patch("pns_map_scanner.verification._flat_sibling_correspondence") as scan:
                    result = verify_city_body(body, _reference())
                self.assertEqual(result.flat_correspondence, FlatSiblingCorrespondence())
                scan.assert_not_called()

    def test_city_and_flat_verification_reuse_one_json_parse(self):
        root = {"content": [_city(serverId=17, playerId=987654321)], "players": [_flat()]}
        with patch("pns_map_scanner.verification._load", wraps=verification._load) as load:
            result = _verify(root)
        load.assert_called_once()
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.flat_correspondence.status, "unique_name_xy")

    def test_flat_result_never_repairs_strict_city_or_canonical_session(self):
        root = {"content": [_city()], "players": [_flat(playerId=987654321, serverId=17)]}
        result = CityVerificationSession(_reference()).verify(_body(root))
        self.assertEqual(result.status, "no_match")
        self.assertEqual(result.correspondence.status, "unique_name_xy_level")
        self.assertEqual(result.correspondence.region_check, "absent")
        self.assertEqual(result.flat_correspondence.status, "unique_name_xy")
        self.assertEqual(result.id_observation.status, "invalidated")
        self.assertEqual(result.id_observation.reason, "invalid_player_id")
        self.assertEqual(result.id_observation.observations, 0)

    def test_flat_without_city_correspondence_does_not_start_session(self):
        result = CityVerificationSession(_reference()).verify(
            _body({"players": [_flat(playerId=987654321)]}))
        self.assertEqual(result.flat_correspondence.status, "unique_name_xy")
        self.assertEqual(result.id_observation.status, "not_observed")
        self.assertEqual(result.id_observation.observations, 0)

    def test_flat_ambiguity_does_not_change_valid_canonical_id_observation(self):
        root = {"content": [_city(serverId=17, playerId=987654321)],
                "players": [_flat(), _flat()]}
        result = CityVerificationSession(_reference()).verify(_body(root))
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.flat_correspondence.status, "ambiguous_match")
        self.assertEqual(result.id_observation.status, "insufficient")
        self.assertEqual(result.id_observation.observations, 1)

    def test_static_repr_asdict_and_json_contain_no_source_values_or_unknown_labels(self):
        first = _flat(**dict.fromkeys(_FIELDS, "PrivateSyntheticIdentity"))
        first["PrivateSyntheticNestedKey"] = {"PrivateSyntheticSecret": 987654321}
        second = _flat(**dict.fromkeys(_FIELDS, "DifferentSyntheticIdentity"))
        result = _verify({"PrivateSyntheticArray": [first]})
        other = _verify({"DifferentSyntheticArray": [second]})
        self.assertEqual(result, other)
        safe = repr(result) + repr(asdict(result)) + json.dumps(asdict(result), ensure_ascii=False)
        for private in (_NAME, "PrivateSyntheticIdentity", "PrivateSyntheticArray",
                        "PrivateSyntheticNestedKey", "PrivateSyntheticSecret", "987654321"):
            self.assertNotIn(private, safe)
