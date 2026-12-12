from io import BytesIO
import json
import unittest

from pns_map_scanner.verification import read_city_reference


class ReferenceInputTests(unittest.TestCase):
    def test_bounded_utf8_stdin_reference_is_private(self):
        data = dict(server_id=17, x=123, y=456, city_level=22, player_name="Synthetic 城")
        item = read_city_reference(BytesIO(json.dumps(data, ensure_ascii=False).encode() + b"\n"))
        self.assertEqual(item.player_name, data["player_name"])
        self.assertNotIn(data["player_name"], repr(item))

    def test_invalid_input_is_static_and_cannot_smuggle_extra_fields(self):
        inputs = [b"", b"x" * 4097, b"[]", b"null", b"{bad-json}",
                  b'{"server_id":17,"x":1,"y":2,"city_level":3,"token":"SyntheticSecret"}',
                  b'{"server_id":17,"x":1,"y":2,"city_level":3,"x":1}',
                  b'{"server_id":true,"x":1,"y":2,"city_level":3}',
                  b'{"server_id":17,"x":1,"y":2}', b"\xff"]
        for body in inputs:
            with self.subTest(length=len(body)):
                with self.assertRaisesRegex(ValueError, "^Invalid city reference$"):
                    read_city_reference(BytesIO(body))
