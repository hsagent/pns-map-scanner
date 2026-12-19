from __future__ import annotations

import json
import unittest

from pns_map_scanner.framing import CandidateRoute
from pns_map_scanner.map_session import (
    CMD_ENTER_ASSIGN_MAP,
    CMD_LEFT_ASSIGN_MAP,
    CMD_MOVE_ASSIGN,
    ELEM_TYPE_CASTLE,
    LIVE_WORLDMAP_SOURCE,
    MAP_TYPE_WORLD_MAP,
    MapSession,
    WORLDMAP_MODULE_ID,
)
from pns_map_scanner.schema import ShapeLimits


def _route(module_id: int, command_id: int) -> CandidateRoute:
    return CandidateRoute(module_id=module_id, command_id=command_id)


def _body(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _castle(
    *,
    elem_id: int = 123456,
    x: int = 210,
    y: int = 340,
    name: str = "SyntheticCastle",
    level: int = 32,
    union_id: int = 777,
    shield_end: int = 1_800_000_000_000,
    has_shield: bool = True,
    had_fire: bool = False,
) -> dict:
    return {
        "elemType": ELEM_TYPE_CASTLE,
        "elemId": elem_id,
        "x": x,
        "y": y,
        "content": {
            "playerName": name,
            "cityLevel": level,
            "unionId": union_id,
            "codeName": "TAG",
            "unionName": "Synthetic Union",
            "shieldEnd": shield_end,
            "hasShield": has_shield,
            "hadFire": had_fire,
            "coords": [{"x": x, "y": y}],
        },
    }


class MapSessionTests(unittest.TestCase):
    def test_move_ignored_without_active_enter_context(self):
        session = MapSession()
        event = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_MOVE_ASSIGN),
            _body({"result": 0, "content": [_castle()]}),
            observed_utc="2026-12-14T20:00:00+00:00",
        )
        self.assertEqual(event.action, "move_ignored_no_context")
        self.assertIsNone(event.context)
        self.assertEqual(event.players, ())
        self.assertIsNone(session.active_context)

    def test_enter_move_left_lifecycle_extracts_castles_and_resets(self):
        session = MapSession()
        non_castle = {
            "elemType": 5,
            "elemId": 999999,
            "x": 10,
            "y": 20,
            "content": {"resId": 1},
        }
        malformed = {"elemType": ELEM_TYPE_CASTLE, "elemId": 0, "x": 1, "y": 2, "content": {"playerName": "Bad"}}
        enter = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({
                "result": 0,
                "mapType": MAP_TYPE_WORLD_MAP,
                "mapId": 100,
                "sid": 501,
                "content": [_castle(elem_id=101, name="Alpha"), non_castle, malformed],
            }),
            observed_utc="2026-12-14T20:00:00+00:00",
        )
        self.assertEqual(enter.action, "enter_opened")
        self.assertIsNotNone(enter.context)
        self.assertEqual(enter.context.server_id, 501)
        self.assertEqual(enter.context.map_type, 0)
        self.assertEqual(enter.context.map_id, 100)
        self.assertEqual(enter.non_castle_entries, 1)
        self.assertEqual(enter.malformed_entries, 1)
        self.assertEqual(len(enter.players), 1)
        player = enter.players[0]
        self.assertEqual(player.player_id, "101")
        self.assertEqual(player.player_name, "Alpha")
        self.assertEqual(player.server_id, 501)
        self.assertEqual(player.city_level, 32)
        self.assertEqual((player.x, player.y), (210, 340))
        self.assertEqual(player.union_id, "777")
        self.assertEqual(player.union_tag, "TAG")
        self.assertEqual(player.shield_end_ms, 1_800_000_000_000)
        self.assertTrue(player.observed_has_shield)
        self.assertFalse(player.observed_had_fire)
        self.assertEqual(player.source, LIVE_WORLDMAP_SOURCE)

        move = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_MOVE_ASSIGN),
            _body({
                "result": 0,
                "content": [_castle(elem_id=202, x=220, y=350, name="Beta", union_id=0, shield_end=0, has_shield=False)],
            }),
            observed_utc="2026-12-14T20:00:05+00:00",
        )
        self.assertEqual(move.action, "move_ingested")
        self.assertEqual(len(move.players), 1)
        self.assertEqual(move.players[0].player_id, "202")
        self.assertEqual(move.players[0].server_id, 501)
        self.assertEqual(move.players[0].union_id, "0")
        self.assertIsNone(move.players[0].union_tag)
        self.assertIsNone(move.players[0].union_name)
        self.assertEqual(move.players[0].shield_end_ms, 0)
        self.assertFalse(move.players[0].observed_has_shield)

        left = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_LEFT_ASSIGN_MAP),
            _body({"result": 0}),
            observed_utc="2026-12-14T20:00:10+00:00",
        )
        self.assertEqual(left.action, "left_closed")
        self.assertIsNone(left.context)
        self.assertIsNone(session.active_context)

        after_left = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_MOVE_ASSIGN),
            _body({"result": 0, "content": [_castle(elem_id=303, name="Gamma")]}),
            observed_utc="2026-12-14T20:00:15+00:00",
        )
        self.assertEqual(after_left.action, "move_ignored_no_context")
        self.assertEqual(after_left.players, ())

    def test_enter_fail_closed_on_nonzero_result_non_world_map_or_invalid_sid(self):
        session = MapSession()
        # Open valid context first.
        opened = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({"result": 0, "mapType": 0, "sid": 42, "content": []}),
        )
        self.assertEqual(opened.action, "enter_opened")
        self.assertIsNotNone(session.active_context)

        # Non-zero result clears previous context.
        rejected = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({"result": -10002, "mapType": 0, "sid": 42, "content": [_castle()]}),
        )
        self.assertEqual(rejected.action, "enter_rejected")
        self.assertEqual(rejected.error, "nonzero_result")
        self.assertIsNone(session.active_context)

        # Non-world mapType is rejected.
        rejected_type = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({"result": 0, "mapType": 2, "sid": 42, "content": [_castle()]}),
        )
        self.assertEqual(rejected_type.action, "enter_rejected")
        self.assertEqual(rejected_type.error, "non_world_map")
        self.assertIsNone(session.active_context)

        # Missing or non-positive sid is rejected.
        for bad_sid in (0, -1, True, "42"):
            rejected_sid = session.observe_frame(
                _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
                _body({"result": 0, "mapType": 0, "sid": bad_sid, "content": [_castle()]}),
            )
            self.assertEqual(rejected_sid.action, "enter_rejected")
            self.assertEqual(rejected_sid.error, "invalid_sid")
            self.assertIsNone(session.active_context)

    def test_move_kicked_to_city_clears_context_and_reset_clears_context(self):
        session = MapSession()
        session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({"result": 0, "mapType": 0, "sid": 77, "content": []}),
        )
        kicked = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_MOVE_ASSIGN),
            _body({"result": -10002, "content": [_castle()]}),
        )
        self.assertEqual(kicked.action, "move_rejected")
        self.assertEqual(kicked.error, "kicked_to_city")
        self.assertIsNone(session.active_context)

        session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({"result": 0, "mapType": 0, "sid": 77, "content": []}),
        )
        session.reset()
        self.assertIsNone(session.active_context)

    def test_unrelated_routes_and_limit_errors(self):
        session = MapSession(limits=ShapeLimits(max_body_bytes=64))
        unrelated = session.observe_frame(_route(801, 1), _body({"result": 0}))
        self.assertEqual(unrelated.action, "unrelated")
        too_large = session.observe_frame(
            _route(WORLDMAP_MODULE_ID, CMD_ENTER_ASSIGN_MAP),
            _body({"result": 0, "mapType": 0, "sid": 77, "content": [_castle()]}),
        )
        self.assertEqual(too_large.action, "enter_rejected")
        self.assertEqual(too_large.error, "body_limit")


if __name__ == "__main__":
    unittest.main()
