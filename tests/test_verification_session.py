from __future__ import annotations

from dataclasses import asdict
import json
import unittest

from pns_map_scanner.verification import (
    CityIdObservation, CityReference, CityVerificationSession, verify_city_body,
)


_NAME = "Synthetic Élan 城 🌍"
_PLAYER_ID = 987654321
_OTHER_ID = 1122334455


def _reference(**changes) -> CityReference:
    values = dict(server_id=17, x=123, y=456, city_level=22, player_name=_NAME)
    values.update(changes)
    return CityReference(**values)


def _entry(*, outer=None, inner=None) -> dict:
    item = {
        "x": 123, "y": 456,
        "content": {
            "serverId": 17, "cityLevel": 22, "playerName": _NAME,
            "playerId": _PLAYER_ID, "id": 876543219,
            "hasShield": True, "shieldEnd": 123456789,
            "coords": [{"x": 123, "y": 456}],
        },
    }
    item.update(outer or {})
    item["content"].update(inner or {})
    return item


def _body(*entries, marker=None) -> bytes:
    root = {"content": list(entries)}
    if marker is not None:
        root["syntheticMarker"] = marker
    return json.dumps(root, ensure_ascii=False).encode("utf-8")


def _without_region() -> dict:
    item = _entry()
    del item["content"]["serverId"]
    return item


class CityVerificationSessionTests(unittest.TestCase):
    def assertObservation(self, observation, status, count, reason, context=None):
        self.assertIsInstance(observation, CityIdObservation)
        self.assertEqual(observation.status, status)
        self.assertEqual(observation.observations, count)
        self.assertEqual(observation.reason, reason)
        if context is not None:
            self.assertEqual(observation.region_context, context)

    def test_pure_verifier_does_not_create_an_id_observation(self):
        body = _body(_entry())
        result = verify_city_body(body, _reference())
        self.assertEqual(result.status, "unique_match")
        self.assertEqual(result.id_observation.status, "not_requested")
        self.assertEqual(result.id_observation.observations, 0)
        self.assertEqual(verify_city_body(body, _reference()), result)

    def test_session_without_reference_name_never_tracks_ids(self):
        session = CityVerificationSession(_reference(player_name=None))
        expected = CityIdObservation("not_requested", 0, "not_requested", "unconfirmed")
        self.assertEqual(session.summary, expected)
        for body in (_body(_entry()), _body(_entry(inner={"playerId": _OTHER_ID})), b"invalid JSON"):
            with self.subTest(body_size=len(body)):
                self.assertEqual(session.verify(body).id_observation, expected)
                self.assertEqual(session.summary, expected)

    def test_first_distinct_target_is_insufficient_and_keeps_strict_verification(self):
        session = CityVerificationSession(_reference())
        result = session.verify(_body(_entry()))
        pure = verify_city_body(_body(_entry()), _reference())
        self.assertEqual(result.status, pure.status)
        self.assertEqual(result.correspondence, pure.correspondence)
        self.assertEqual(result.entity_profile, pure.entity_profile)
        self.assertEqual(result.checks, pure.checks)
        self.assertObservation(result.id_observation, "insufficient", 1, "first_observation", "matched")
        self.assertEqual(session.summary, result.id_observation)

    def test_second_distinct_body_with_equal_id_reports_unchanged(self):
        session = CityVerificationSession(_reference())
        session.verify(_body(_entry(), marker=1))
        result = session.verify(_body(_entry(), marker=2))
        self.assertObservation(result.id_observation, "unchanged", 2, "equal_player_id", "matched")
        self.assertEqual(session.summary, result.id_observation)

    def test_different_id_is_sticky_and_stops_observation_counting(self):
        session = CityVerificationSession(_reference())
        session.verify(_body(_entry(), marker=1))
        changed = session.verify(_body(_entry(inner={"playerId": _OTHER_ID}), marker=2))
        self.assertObservation(changed.id_observation, "changed", 2, "different_player_id", "matched")
        for body in (_body(_entry(), marker=3), _body(_entry(inner={"playerId": _OTHER_ID}), marker=4)):
            self.assertEqual(session.verify(body).id_observation, changed.id_observation)
            self.assertEqual(session.summary, changed.id_observation)

    def test_identical_a_a_and_a_b_a_bodies_are_not_counted_twice(self):
        session = CityVerificationSession(_reference())
        first_body = _body(_entry(), marker=1)
        second_body = _body(_entry(), marker=2)
        first = session.verify(first_body).id_observation
        self.assertObservation(session.verify(first_body).id_observation, "insufficient", 1, "duplicate_body", "matched")
        self.assertEqual(session.summary, first)
        second = session.verify(second_body).id_observation
        self.assertObservation(second, "unchanged", 2, "equal_player_id", "matched")
        self.assertObservation(session.verify(first_body).id_observation, "unchanged", 2, "duplicate_body", "matched")
        self.assertEqual(session.summary, second)

    def test_whitespace_different_json_is_an_explicit_distinct_body_limitation(self):
        session = CityVerificationSession(_reference())
        body = _body(_entry())
        session.verify(body)
        result = session.verify(b" " + body + b"\n")
        self.assertObservation(result.id_observation, "unchanged", 2, "equal_player_id", "matched")

    def test_absent_region_is_allowed_but_context_remains_unconfirmed(self):
        for first, second, third in (
            (_entry(), _without_region(), _entry()),
            (_without_region(), _entry(), _entry()),
        ):
            with self.subTest(first_region_absent="serverId" not in first["content"]):
                session = CityVerificationSession(_reference())
                session.verify(_body(first, marker=1))
                second_result = session.verify(_body(second, marker=2))
                self.assertObservation(second_result.id_observation, "unchanged", 2, "equal_player_id", "unconfirmed")
                third_result = session.verify(_body(third, marker=3))
                self.assertObservation(third_result.id_observation, "unchanged", 3, "equal_player_id", "unconfirmed")
                self.assertEqual(session.summary, third_result.id_observation)

    def test_all_matching_regions_keep_matched_context(self):
        session = CityVerificationSession(_reference())
        for count in range(1, 4):
            result = session.verify(_body(_entry(), marker=count))
            expected_status = "insufficient" if count == 1 else "unchanged"
            self.assertEqual(result.id_observation.status, expected_status)
            self.assertEqual(result.id_observation.observations, count)
            self.assertEqual(result.id_observation.region_context, "matched")

    def test_conflicting_or_invalid_region_invalidates_before_contributing(self):
        for value in (18, True, False, 17.0, "17", None, {}, [], 0, -1, 1 << 31):
            for with_baseline in (False, True):
                with self.subTest(value_type=type(value).__name__, with_baseline=with_baseline):
                    session = CityVerificationSession(_reference())
                    if with_baseline:
                        session.verify(_body(_entry()))
                    result = session.verify(_body(_entry(inner={"serverId": value})))
                    self.assertObservation(result.id_observation, "invalidated", int(with_baseline), "region_conflict")
                    self.assertEqual(session.summary, result.id_observation)

    def test_invalidated_session_freezes_reason_and_count(self):
        session = CityVerificationSession(_reference())
        session.verify(_body(_entry()))
        invalidated = session.verify(_body(_entry(inner={"serverId": 18}))).id_observation
        for body in (_body(_entry(), marker=2), b"invalid JSON",
                     _body(_entry(inner={"playerId": _OTHER_ID}), marker=3)):
            self.assertEqual(session.verify(body).id_observation, invalidated)
            self.assertEqual(session.summary, invalidated)

    def test_quality_failure_can_invalidate_an_already_changed_session(self):
        invalid_bodies = (
            (_body(_entry(inner={"serverId": 18})), "region_conflict"),
            (_body(_entry(), _entry()), "ambiguous_correspondence"),
            (_body(_entry(), None), "incomplete_body"),
            (b"invalid JSON", "invalid_json"),
            (_body(_entry(inner={"playerId": None})), "invalid_player_id"),
        )
        for body, reason in invalid_bodies:
            with self.subTest(reason=reason):
                session = CityVerificationSession(_reference())
                session.verify(_body(_entry(), marker=1))
                session.verify(_body(_entry(inner={"playerId": _OTHER_ID}), marker=2))
                result = session.verify(body)
                self.assertObservation(result.id_observation, "invalidated", 2, reason)
                self.assertEqual(session.summary, result.id_observation)

    def test_ambiguous_correspondence_invalidates_even_with_one_strict_match(self):
        for other in (_entry(), _entry(inner={"serverId": 18})):
            with self.subTest(other_region=other["content"]["serverId"]):
                session = CityVerificationSession(_reference())
                result = session.verify(_body(_entry(), other))
                self.assertObservation(result.id_observation, "invalidated", 0, "ambiguous_correspondence")
                self.assertEqual(result.correspondence.status, "ambiguous_match")

    def test_malformed_entries_and_entry_limit_invalidate_incomplete_body(self):
        bodies = [_body(_entry(), item) for item in (None, [], {}, {"content": []})]
        bodies.append(_body(_entry(), *({"content": {"id": index}} for index in range(64))))
        for body in bodies:
            with self.subTest(body_size=len(body)):
                session = CityVerificationSession(_reference())
                session.verify(_body(_entry()))
                result = session.verify(body)
                self.assertEqual(result.status, "incomplete")
                self.assertObservation(result.id_observation, "invalidated", 1, "incomplete_body")

    def test_incomplete_before_baseline_waits_without_mutating_summary_or_private_state(self):
        bodies = [_body(_entry(), item) for item in (None, [], {}, {"content": []})]
        bodies.append(_body(_entry(), *({"content": {"id": index}} for index in range(64))))
        for body in bodies:
            with self.subTest(body_size=len(body)):
                session = CityVerificationSession(_reference())
                before = session.summary
                self.assertObservation(before, "not_observed", 0, "not_observed", "unconfirmed")
                result = session.verify(body)
                self.assertEqual(result.status, "incomplete")
                self.assertTrue(result.truncated)
                self.assertObservation(result.id_observation, "not_observed", 0,
                                       "waiting_for_complete_body", "unconfirmed")
                self.assertEqual(session.summary, before)
                self.assertIsNone(session._player_id)
                self.assertEqual(session._digests, set())

    def test_repeated_prebaseline_incomplete_bodies_do_not_use_observation_budget(self):
        session = CityVerificationSession(_reference())
        before = session.summary
        for marker in range(65):
            result = session.verify(_body(_entry(inner={"playerId": None}), None, marker=marker))
            self.assertObservation(result.id_observation, "not_observed", 0,
                                   "waiting_for_complete_body", "unconfirmed")
            self.assertEqual(session.summary, before)
            self.assertIsNone(session._player_id)
            self.assertEqual(session._digests, set())
        result = session.verify(_body(_entry(), marker=65))
        self.assertObservation(result.id_observation, "insufficient", 1, "first_observation", "matched")

    def test_prebaseline_incomplete_does_not_set_unconfirmed_context_for_later_complete_body(self):
        session = CityVerificationSession(_reference())
        session.verify(_body(_without_region(), None))
        first = session.verify(_body(_entry(), marker=1))
        self.assertObservation(first.id_observation, "insufficient", 1, "first_observation", "matched")
        result = session.verify(_body(_entry(), marker=2))
        self.assertObservation(result.id_observation, "unchanged", 2, "equal_player_id", "matched")

    def test_truncated_invalid_json_before_baseline_is_terminal(self):
        bodies = (b'{"content":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
                  b'{"content":[],"padding":' + b'[' * 33 + b']' * 33 + b'}')
        for body in bodies:
            with self.subTest(body_size=len(body)):
                session = CityVerificationSession(_reference())
                result = session.verify(body)
                self.assertEqual(result.status, "invalid_json")
                self.assertTrue(result.truncated)
                self.assertObservation(result.id_observation, "invalidated", 0, "invalid_json", "unconfirmed")
                self.assertEqual(session.summary, result.id_observation)

    def test_invalidated_before_baseline_cannot_recover_through_incomplete_body(self):
        invalid_bodies = (
            (b"invalid JSON", "invalid_json"),
            (_body(_entry(inner={"serverId": 18})), "region_conflict"),
            (_body(_entry(), _entry()), "ambiguous_correspondence"),
            (_body(_entry(inner={"playerId": None})), "invalid_player_id"),
        )
        for body, reason in invalid_bodies:
            with self.subTest(reason=reason):
                session = CityVerificationSession(_reference())
                invalidated = session.verify(body).id_observation
                self.assertObservation(invalidated, "invalidated", 0, reason)
                for later in (_body(_entry(), None), _body(_entry(), marker=1)):
                    self.assertEqual(session.verify(later).id_observation, invalidated)
                    self.assertEqual(session.summary, invalidated)
                    self.assertIsNone(session._player_id)
                    self.assertEqual(session._digests, set())

    def test_invalid_json_types_bounds_and_malformed_input_invalidate(self):
        bodies = (
            b"not JSON", _body(_entry()) + b" trailing",
            b'{"content":[],"content":[]}', b'{"content":[],"value":NaN}',
            b'{"content":[],"value":Infinity}', b'{"content":[],"value":1e9999}',
            b'{"content":[],"value":"\xff"}',
            b'{"content":[],"padding":"' + b"x" * (64 * 1024) + b'"}',
            b'{"content":[],"padding":' + b'[' * 33 + b']' * 33 + b'}',
            "not bytes", None,
        )
        for body in bodies:
            with self.subTest(body_type=type(body).__name__):
                session = CityVerificationSession(_reference())
                session.verify(_body(_entry()))
                result = session.verify(body)
                self.assertEqual(result.status, "invalid_json")
                self.assertObservation(result.id_observation, "invalidated", 1, "invalid_json")

    def test_no_match_and_invalid_shape_do_not_change_summary_or_count(self):
        bodies = (
            _body(), _body(_entry(inner={"playerName": "Synthetic Other"})),
            _body(_entry(outer={"x": 999})),
            _body({"x": 123, "y": 456, "content": {"id": 876543219}}),
            b"null", b"[]", b"{}", b'{"content":{}}',
        )
        for with_baseline in (False, True):
            session = CityVerificationSession(_reference())
            if with_baseline:
                session.verify(_body(_entry()))
            before = session.summary
            for body in bodies:
                with self.subTest(with_baseline=with_baseline, body_size=len(body)):
                    result = session.verify(body)
                    self.assertIn(result.status, ("no_match", "invalid_shape"))
                    self.assertEqual(result.id_observation.status, before.status)
                    self.assertEqual(result.id_observation.observations, before.observations)
                    self.assertEqual(result.id_observation.region_context, before.region_context)
                    self.assertEqual(result.id_observation.reason, "not_observed")
                    self.assertEqual(session.summary, before)

    def test_player_id_is_a_bounded_strict_integer_without_id_or_outer_fallback(self):
        for value in (True, False, 0, -1, 1.0, str(_PLAYER_ID), None, {}, [], 1 << 63):
            with self.subTest(value_type=type(value).__name__):
                item = _entry(outer={"playerId": _PLAYER_ID}, inner={"playerId": value})
                result = CityVerificationSession(_reference()).verify(_body(item))
                self.assertEqual(result.correspondence.status, "unique_name_xy_level")
                self.assertObservation(result.id_observation, "invalidated", 0, "invalid_player_id")
        item = _entry(outer={"playerId": _PLAYER_ID})
        del item["content"]["playerId"]
        result = CityVerificationSession(_reference()).verify(_body(item))
        self.assertObservation(result.id_observation, "invalidated", 0, "invalid_player_id")

    def test_player_id_minimum_and_maximum_are_accepted_without_coercion(self):
        for value in (1, (1 << 63) - 1):
            with self.subTest(boundary=value):
                session = CityVerificationSession(_reference())
                session.verify(_body(_entry(inner={"playerId": value}), marker=1))
                result = session.verify(_body(_entry(inner={"playerId": value}), marker=2))
                self.assertObservation(result.id_observation, "unchanged", 2, "equal_player_id", "matched")

    def test_sixty_four_observations_allowed_and_sixty_fifth_invalidates(self):
        session = CityVerificationSession(_reference())
        first_body = _body(_entry(), marker=0)
        for index in range(64):
            result = session.verify(_body(_entry(), marker=index))
            self.assertEqual(result.id_observation.observations, index + 1)
        before = session.summary
        self.assertObservation(before, "unchanged", 64, "equal_player_id", "matched")
        self.assertObservation(session.verify(first_body).id_observation, "unchanged", 64, "duplicate_body", "matched")
        self.assertEqual(session.summary, before)
        result = session.verify(_body(_entry(), marker=64))
        self.assertObservation(result.id_observation, "invalidated", 64, "observation_limit")
        self.assertEqual(session.verify(first_body).id_observation, result.id_observation)
        self.assertEqual(session.summary, result.id_observation)

    def test_close_is_idempotent_and_rejects_further_verification(self):
        session = CityVerificationSession(_reference())
        body = _body(_entry())
        session.verify(body)
        session.close()
        expected = CityIdObservation("closed", 0, "closed", "unconfirmed")
        self.assertEqual(session.summary, expected)
        session.close()
        self.assertEqual(session.summary, expected)
        with self.assertRaisesRegex(ValueError, "^Verification session is closed$"):
            session.verify(body)

    def test_new_session_resets_changed_state_and_remembers_no_previous_body(self):
        first_body = _body(_entry())
        old_session = CityVerificationSession(_reference())
        old_session.verify(first_body)
        old_session.verify(_body(_entry(inner={"playerId": _OTHER_ID})))
        self.assertEqual(old_session.summary.status, "changed")
        old_session.close()
        new_session = CityVerificationSession(_reference())
        result = new_session.verify(first_body)
        self.assertObservation(result.id_observation, "insufficient", 1, "first_observation", "matched")
        self.assertEqual(old_session.summary.status, "closed")

    def test_result_and_session_diagnostics_do_not_expose_values_or_digests(self):
        session = CityVerificationSession(_reference())
        item = _entry()
        item["PrivateSyntheticKey"] = "PrivateSyntheticValue"
        item["content"]["accountToken"] = "PrivateSyntheticToken"
        result = session.verify(_body(item))
        safe = repr(result) + repr(asdict(result)) + repr(session) + repr(asdict(session.summary))
        for private in (_NAME, str(_PLAYER_ID), "876543219", "123456789",
                        "PrivateSyntheticKey", "PrivateSyntheticValue",
                        "PrivateSyntheticToken", "accountToken"):
            self.assertNotIn(private, safe)
        self.assertEqual(set(asdict(result.id_observation)), {"status", "observations", "reason", "region_context"})
        self.assertEqual(set(asdict(session.summary)), {"status", "observations", "reason", "region_context"})
        self.assertNotIn("digest", safe.lower())
        session.close()
        self.assertNotIn(_NAME, repr(session))
        self.assertNotIn(str(_PLAYER_ID), repr(session))
