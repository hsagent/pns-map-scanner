from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib
import io
import json
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from pns_map_scanner import client_text


def _record(buffer, name, text):
    key = name.encode("ascii")
    buffer.extend(struct.pack("<I", len(key)))
    position = len(buffer)
    buffer.extend(key)
    buffer.extend(b"\0" * (-len(buffer) % 4))
    length_offset = len(buffer)
    encoded = bytes(value ^ 0x5D for value in text)
    buffer.extend(struct.pack("<I", len(encoded)))
    start = len(buffer)
    buffer.extend(encoded)
    return position, length_offset, start, len(encoded)


def synthetic_source(*, texts=None, names=client_text.ASSET_NAMES, prefix=b"synthetic"):
    buffer = bytearray(prefix)
    records = {}
    for index, name in enumerate(names):
        text = (texts or {}).get(name, f"local synthetic = {index}\n-- data only\n".encode())
        records[name] = _record(buffer, name, text)
        buffer.extend(b"end")
    return bytes(buffer), records


def digest(data):
    return hashlib.sha256(data).hexdigest()


class DecodeClientTextTests(unittest.TestCase):
    def assert_rejected(self, data, code):
        with self.assertRaisesRegex(client_text.ClientTextError, "^" + code + "$"):
            client_text.decode_textassets(data)

    def test_fixed_allowlist_and_limits(self):
        self.assertEqual(client_text.ASSET_NAMES, (
            "CommandCenter", "CityData", "MapCommand", "WorldMapController",
            "WorldmapCommand", "PlayerData",
        ))
        self.assertEqual(client_text.MAP_DATA_ASSET_NAMES, ("MapData",))
        self.assertEqual(client_text.MAP_CONFIG_ASSET_NAMES, ("MapConfig",))
        self.assertEqual(client_text.MAP_ROUTING_ASSET_NAMES, ("Destination", "MapType"))
        self.assertEqual(client_text.MAP_DISPATCH_ASSET_NAMES, ("GameLuaCommand",))
        self.assertEqual(client_text.PROFILE_NAMES,
                         ("map-commands", "map-data", "map-config", "map-routing", "map-dispatch"))
        self.assertEqual(client_text.MAX_INPUT_BYTES, 64 * 1024**2)
        self.assertEqual(client_text.MAX_SCRIPT_BYTES, 2 * 1024**2)
        self.assertEqual(client_text.MAX_TOTAL_DECODED_BYTES, 16 * 1024**2)

    def test_decodes_all_six_in_fixed_order_with_offsets_and_both_hashes(self):
        text = "  local synthetic = 'Тест 🌍'\n".encode()
        data, records = synthetic_source(texts={"CityData": text})
        assets = client_text.decode_textassets(data)
        self.assertEqual(tuple(asset.name for asset in assets), client_text.ASSET_NAMES)
        self.assertEqual(assets[1].decoded_bytes, text)
        self.assertEqual(assets[1].text, text.decode())
        for asset in assets:
            self.assertEqual((asset.name_offset, asset.script_length_offset,
                              asset.script_offset, asset.script_size), records[asset.name])
            encoded = data[asset.script_offset:asset.script_offset + asset.script_size]
            self.assertEqual(asset.encoded_sha256, digest(encoded))
            self.assertEqual(asset.decoded_sha256, digest(asset.decoded_bytes))
            self.assertNotIn("data only", repr(asset))

    def test_absolute_alignment_with_unaligned_name_record(self):
        data, records = synthetic_source(prefix=b"x")
        first = records[client_text.ASSET_NAMES[0]]
        self.assertEqual(first[0] % 4, 1)
        self.assertEqual(first[1] % 4, 0)
        self.assertEqual(first[1], (first[0] + len(client_text.ASSET_NAMES[0]) + 3) & ~3)
        self.assertEqual(len(client_text.decode_textassets(data)), 6)

    def test_unprefixed_and_wrong_length_decoys_are_ignored(self):
        data, _ = synthetic_source(prefix=b"CommandCenter\0\x03\0\0\0CityData raw")
        self.assertEqual(len(client_text.decode_textassets(data)), 6)

    def test_each_required_name_is_mandatory(self):
        for name in client_text.ASSET_NAMES:
            with self.subTest(name=name):
                data, _ = synthetic_source(names=tuple(item for item in client_text.ASSET_NAMES if item != name))
                self.assert_rejected(data, "missing_asset")

    def test_duplicate_valid_and_malformed_candidates_are_both_ambiguous(self):
        data, _ = synthetic_source()
        for text in (b"local duplicate = 1", b""):
            with self.subTest(valid=bool(text)):
                duplicate = bytearray(data)
                _record(duplicate, "CityData", text)
                self.assert_rejected(bytes(duplicate), "ambiguous_asset")

    def test_wrong_name_length_prefix_does_not_count_as_required_asset(self):
        data, records = synthetic_source()
        broken = bytearray(data)
        struct.pack_into("<I", broken, records["CommandCenter"][0] - 4, 1)
        self.assert_rejected(bytes(broken), "missing_asset")

    def test_input_type_and_size_are_bounded(self):
        self.assert_rejected(bytearray(b"synthetic"), "invalid_input_type")
        self.assert_rejected(b"", "input_size_limit")
        data, _ = synthetic_source()
        with patch.object(client_text, "MAX_INPUT_BYTES", len(data)):
            self.assertEqual(len(client_text.decode_textassets(data)), 6)
            self.assert_rejected(data + b"x", "input_size_limit")

    def test_zero_and_oversized_scripts_are_rejected(self):
        data, records = synthetic_source()
        for size in (0, client_text.MAX_SCRIPT_BYTES + 1, 0xFFFFFFFF):
            with self.subTest(size=size):
                broken = bytearray(data)
                struct.pack_into("<I", broken, records["CommandCenter"][1], size)
                self.assert_rejected(bytes(broken), "script_size_limit")

    def test_exact_script_limit_is_accepted(self):
        text = b"--" + b" " * (client_text.MAX_SCRIPT_BYTES - 2)
        data, _ = synthetic_source(texts={"CommandCenter": text})
        self.assertEqual(client_text.decode_textassets(data)[0].script_size, len(text))

    def test_total_decoded_limit_is_enforced_before_decode(self):
        data, records = synthetic_source()
        total = sum(record[3] for record in records.values())
        with patch.object(client_text, "MAX_TOTAL_DECODED_BYTES", total):
            self.assertEqual(len(client_text.decode_textassets(data)), 6)
        with patch.object(client_text, "MAX_TOTAL_DECODED_BYTES", total - 1):
            self.assert_rejected(data, "decoded_size_limit")

    def test_truncated_length_and_script_are_rejected(self):
        data, records = synthetic_source()
        length_at = records["PlayerData"][1]
        self.assert_rejected(data[:length_at + 2], "truncated_script_length")
        start, size = records["PlayerData"][2:]
        self.assert_rejected(data[:start + size - 1], "truncated_script")

    def test_invalid_utf8_nul_and_unexpected_lua_head_are_rejected(self):
        for text, code in ((b"local x = '\xff'", "invalid_script_utf8"),
                           (b"local x = '\0'", "script_contains_nul"),
                           (b"print('synthetic')", "invalid_script_head")):
            with self.subTest(code=code):
                data, _ = synthetic_source(texts={"PlayerData": text})
                self.assert_rejected(data, code)

    def test_reviewed_lua_heads_are_accepted_as_inert_data(self):
        for text in (b"-- synthetic", b"module('synthetic')", b"require('synthetic')",
                     b"PlayerData = {}", b"\r\nlocal synthetic = 1"):
            with self.subTest(text=text):
                data, _ = synthetic_source(texts={"PlayerData": text})
                self.assertEqual(client_text.decode_textassets(data)[-1].decoded_bytes, text)

    def test_selected_records_cannot_overlap(self):
        # The outer decoded comment is valid text, but contains another record.
        buffer = bytearray(b"synthetic")
        key = b"CommandCenter"
        buffer.extend(struct.pack("<I", len(key)))
        buffer.extend(key)
        buffer.extend(b"\0" * (-len(buffer) % 4))
        outer_length = len(buffer)
        buffer.extend(b"\0" * 4)
        outer_start = len(buffer)
        buffer.extend(b"pp")  # XOR-5d comment prefix.
        _record(buffer, "CityData", b"local synthetic = 1")
        struct.pack_into("<I", buffer, outer_length, len(buffer) - outer_start)
        for name in client_text.ASSET_NAMES[2:]:
            _record(buffer, name, b"local synthetic = 1")
        self.assert_rejected(bytes(buffer), "overlapping_assets")


class ExtractClientTextTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "synthetic.cab"
        self.output = self.root / "new-output"
        self.data, _ = synthetic_source()
        self.source.write_bytes(self.data)

    def extract(self, **overrides):
        arguments = dict(input_path=self.source, output_path=self.output,
                         expected_sha256=digest(self.data))
        arguments.update(overrides)
        return client_text.extract_client_text(**arguments)

    def test_writes_only_fixed_filenames_and_provenance_after_full_validation(self):
        original_open = Path.open
        with patch.object(Path, "open", autospec=True, side_effect=original_open) as opening:
            counts = self.extract()
        self.assertEqual(counts.assets_written, 6)
        self.assertEqual(counts.decoded_bytes, sum(asset.script_size for asset in client_text.decode_textassets(self.data)))
        self.assertEqual(sorted(path.name for path in self.output.iterdir()),
                         [f"asset{index:02d}.lua.txt" for index in range(6)] + ["manifest.json"])
        source_modes = [call.args[1] for call in opening.call_args_list if call.args[0] == self.source]
        self.assertEqual(source_modes, ["rb"])
        manifest = json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["profile"], "map-commands")
        self.assertEqual(manifest["source"], {
            "file_name": self.source.name, "resolved_path": str(self.source.resolve()),
            "sha256": digest(self.data), "size": len(self.data),
        })
        self.assertEqual(manifest["xor_byte"], 0x5D)
        for index, entry in enumerate(manifest["assets"]):
            self.assertEqual(entry["source_name"], client_text.ASSET_NAMES[index])
            decoded = (self.output / entry["output_file"]).read_bytes()
            self.assertEqual(entry["decoded_sha256"], digest(decoded))
            self.assertEqual(entry["name_length_offset"] + 4, entry["name_offset"])
            self.assertEqual(entry["script_length_offset"] + 4, entry["script_offset"])
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_source_checksum_is_verified_before_any_parsing_or_output(self):
        self.source.write_bytes(b"private malformed source")
        with patch.object(client_text, "decode_textassets", side_effect=AssertionError("must not parse")):
            with self.assertRaisesRegex(client_text.ClientTextError, "^source_hash_mismatch$"):
                self.extract()
        self.assertFalse(self.output.exists())

    def test_invalid_expected_digest_is_rejected_without_reading_or_writing(self):
        for value in (None, "", "A" * 64, "a" * 63, "g" * 64, "a" * 64 + "\n"):
            with self.subTest(value=value), patch.object(Path, "open", side_effect=AssertionError("no file access")):
                with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_expected_sha256$"):
                    self.extract(expected_sha256=value)
        self.assertFalse(self.output.exists())

    def test_invalid_last_asset_leaves_no_output(self):
        data, _ = synthetic_source(texts={"PlayerData": b"unexpected private text"})
        self.source.write_bytes(data)
        with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_script_head$"):
            self.extract(expected_sha256=digest(data))
        self.assertFalse(self.output.exists())

    def test_existing_output_file_or_directory_is_untouched_and_rejected_before_read(self):
        for directory in (False, True):
            with self.subTest(directory=directory):
                destination = self.root / ("existing-dir" if directory else "existing-file")
                if directory:
                    destination.mkdir()
                    (destination / "keep.txt").write_text("synthetic keep")
                else:
                    destination.write_text("synthetic keep")
                with patch.object(Path, "open", side_effect=AssertionError("no source read")):
                    with self.assertRaisesRegex(client_text.ClientTextError, "^output_exists$"):
                        self.extract(output_path=destination)
                kept = destination / "keep.txt" if directory else destination
                self.assertEqual(kept.read_text(), "synthetic keep")

    def test_dangling_output_symlink_is_rejected_before_read(self):
        try:
            self.output.symlink_to(self.root / "absent-target", target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks unavailable for this synthetic test")
        with patch.object(Path, "open", side_effect=AssertionError("no source read")):
            with self.assertRaisesRegex(client_text.ClientTextError, "^output_exists$"):
                self.extract()
        self.assertTrue(self.output.is_symlink())
        self.assertFalse((self.root / "absent-target").exists())

    def test_output_equal_to_input_or_below_input_cannot_overwrite_source(self):
        for destination in (self.source, self.source / "child"):
            with self.subTest(destination=destination):
                with self.assertRaises(client_text.ClientTextError):
                    self.extract(output_path=destination)
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_missing_output_parent_and_missing_input_leave_no_files(self):
        for overrides in ({"output_path": self.root / "missing" / "new"},
                          {"input_path": self.root / "missing.cab"}):
            with self.subTest(overrides=overrides):
                with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_paths$"):
                    self.extract(**overrides)
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_bounded_read_rejects_an_oversized_source_before_parse(self):
        with patch.object(client_text, "MAX_INPUT_BYTES", len(self.data) - 1):
            with patch.object(client_text, "decode_textassets", side_effect=AssertionError("no parse")):
                with self.assertRaisesRegex(client_text.ClientTextError, "^input_size_limit$"):
                    self.extract()
        self.assertFalse(self.output.exists())

    def test_output_creation_race_cannot_overwrite_existing_path(self):
        original_mkdir = Path.mkdir

        def competing_mkdir(path, *args, **kwargs):
            original_mkdir(path, *args, **kwargs)
            (path / "keep.txt").write_text("synthetic competitor")
            original_mkdir(path, *args, **kwargs)

        with patch.object(Path, "mkdir", autospec=True, side_effect=competing_mkdir):
            with self.assertRaisesRegex(client_text.ClientTextError, "^output_exists$"):
                self.extract()
        self.assertEqual(sorted(path.name for path in self.output.iterdir()), ["keep.txt"])
        self.assertEqual((self.output / "keep.txt").read_text(), "synthetic competitor")

    def test_extracted_text_is_never_executed_or_imported(self):
        data, _ = synthetic_source(texts={"PlayerData": (
            b"local marker = require('synthetic_missing_target')\n"
            b"os.execute('synthetic forbidden command')\n"
        )})
        self.source.write_bytes(data)
        with patch.object(subprocess, "Popen", side_effect=AssertionError("no process")), \
                patch.object(socket, "socket", side_effect=AssertionError("no network")):
            self.extract(expected_sha256=digest(data))
        self.assertIn(b"synthetic_missing_target", (self.output / "asset05.lua.txt").read_bytes())


class MapDataProfileTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.source = self.root / "synthetic.cab"
        self.output = self.root / "new-output"
        self.text = (b"local synthetic = require('synthetic_missing_target')\n"
                     b"os.execute('synthetic forbidden command')\n")
        self.data, self.records = synthetic_source(names=("MapData",), texts={"MapData": self.text})
        self.source.write_bytes(self.data)

    def test_single_map_data_has_exact_offsets_hashes_and_inert_text(self):
        assets = client_text.decode_textassets(self.data, profile="map-data")
        self.assertEqual(len(assets), 1)
        asset = assets[0]
        self.assertEqual(asset.name, "MapData")
        self.assertEqual((asset.name_offset, asset.script_length_offset,
                          asset.script_offset, asset.script_size), self.records["MapData"])
        self.assertEqual(asset.decoded_bytes, self.text)
        self.assertEqual(asset.decoded_sha256, digest(self.text))
        encoded = self.data[asset.script_offset:asset.script_offset + asset.script_size]
        self.assertEqual(asset.encoded_sha256, digest(encoded))

    def test_profiles_select_only_their_fixed_names_and_default_six_is_unchanged(self):
        names = client_text.ASSET_NAMES + ("MapData",)
        data, _ = synthetic_source(names=names)
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data)),
                         client_text.ASSET_NAMES)
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data, profile="map-data")),
                         ("MapData",))
        with self.assertRaisesRegex(client_text.ClientTextError, "^missing_asset$"):
            client_text.decode_textassets(self.data)

    def test_map_data_extract_writes_one_numeric_file_and_profile_manifest(self):
        with patch.object(subprocess, "Popen", side_effect=AssertionError("no process")), \
                patch.object(socket, "socket", side_effect=AssertionError("no network")):
            counts = client_text.extract_client_text(
                self.source, self.output, expected_sha256=digest(self.data), profile="map-data",
            )
        self.assertEqual(counts.assets_written, 1)
        self.assertEqual(counts.decoded_bytes, len(self.text))
        self.assertEqual(sorted(path.name for path in self.output.iterdir()),
                         ["asset00.lua.txt", "manifest.json"])
        self.assertEqual((self.output / "asset00.lua.txt").read_bytes(), self.text)
        manifest = json.loads((self.output / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["profile"], "map-data")
        self.assertEqual([entry["source_name"] for entry in manifest["assets"]], ["MapData"])
        self.assertEqual(manifest["assets"][0]["decoded_sha256"], digest(self.text))
        self.assertEqual(self.source.read_bytes(), self.data)

    def test_missing_or_duplicate_map_data_fails_before_output(self):
        missing, _ = synthetic_source()
        samples = [(missing, "missing_asset")]
        for text in (b"local duplicate = 1", b""):
            duplicate = bytearray(self.data)
            _record(duplicate, "MapData", text)
            samples.append((bytes(duplicate), "ambiguous_asset"))
        for data, code in samples:
            with self.subTest(code=code, size=len(data)):
                self.source.write_bytes(data)
                with self.assertRaisesRegex(client_text.ClientTextError, "^" + code + "$"):
                    client_text.extract_client_text(
                        self.source, self.output, expected_sha256=digest(data), profile="map-data",
                    )
                self.assertFalse(self.output.exists())

    def test_invalid_map_data_text_fails_before_output(self):
        data, _ = synthetic_source(names=("MapData",), texts={"MapData": b"private invalid text"})
        self.source.write_bytes(data)
        with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_script_head$"):
            client_text.extract_client_text(
                self.source, self.output, expected_sha256=digest(data), profile="map-data",
            )
        self.assertFalse(self.output.exists())

    def test_unknown_profiles_fail_before_any_path_or_file_access(self):
        for profile in ("MapData", "arbitrary-name", "", None, ["MapData"], {"MapData": 1}):
            with self.subTest(profile=profile), \
                    patch.object(client_text, "_checked_paths", side_effect=AssertionError("no path access")), \
                    patch.object(Path, "open", side_effect=AssertionError("no file access")):
                with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_profile$"):
                    client_text.extract_client_text(
                        self.source, self.output, expected_sha256=digest(self.data), profile=profile,
                    )
                with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_profile$"):
                    client_text.decode_textassets(self.data, profile=profile)
        self.assertFalse(self.output.exists())


class MapConfigProfileTests(unittest.TestCase):
    def test_map_config_is_the_only_selected_name_and_other_profiles_are_unchanged(self):
        names = client_text.ASSET_NAMES + ("MapData", "MapConfig", "ArbitraryAsset")
        data, records = synthetic_source(names=names)
        assets = client_text.decode_textassets(data, profile="map-config")
        self.assertEqual(tuple(asset.name for asset in assets), ("MapConfig",))
        asset = assets[0]
        self.assertEqual((asset.name_offset, asset.script_length_offset,
                          asset.script_offset, asset.script_size), records["MapConfig"])
        encoded = data[asset.script_offset:asset.script_offset + asset.script_size]
        self.assertEqual(asset.encoded_sha256, digest(encoded))
        self.assertEqual(asset.decoded_sha256, digest(asset.decoded_bytes))
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data)),
                         client_text.ASSET_NAMES)
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data, profile="map-data")),
                         ("MapData",))

    def test_map_config_extract_is_inert_and_uses_one_numeric_file_and_profile_manifest(self):
        text = (b"MapConfig = {}\n"
                b"os.execute('synthetic forbidden command')\n")
        data, _ = synthetic_source(names=("MapConfig",), texts={"MapConfig": text})
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "synthetic.cab", root / "new-output"
            source.write_bytes(data)
            with patch.object(subprocess, "Popen", side_effect=AssertionError("no process")), \
                    patch.object(socket, "socket", side_effect=AssertionError("no network")):
                counts = client_text.extract_client_text(
                    source, output, expected_sha256=digest(data), profile="map-config",
                )
            self.assertEqual((counts.assets_written, counts.decoded_bytes), (1, len(text)))
            self.assertEqual(sorted(path.name for path in output.iterdir()),
                             ["asset00.lua.txt", "manifest.json"])
            self.assertEqual((output / "asset00.lua.txt").read_bytes(), text)
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-config")
            self.assertEqual([entry["source_name"] for entry in manifest["assets"]], ["MapConfig"])
            self.assertEqual(manifest["assets"][0]["decoded_sha256"], digest(text))
            self.assertEqual(source.read_bytes(), data)

    def test_missing_duplicate_and_invalid_map_config_fail_before_output(self):
        missing, _ = synthetic_source(names=("MapData",))
        valid, _ = synthetic_source(names=("MapConfig",))
        samples = [(missing, "missing_asset")]
        for text in (b"local duplicate = 1", b""):
            duplicate = bytearray(valid)
            _record(duplicate, "MapConfig", text)
            samples.append((bytes(duplicate), "ambiguous_asset"))
        for text, code in ((b"private invalid text", "invalid_script_head"),
                           (b"local x = '\xff'", "invalid_script_utf8"),
                           (b"local x = '\0'", "script_contains_nul")):
            invalid, _ = synthetic_source(names=("MapConfig",), texts={"MapConfig": text})
            samples.append((invalid, code))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "synthetic.cab", root / "new-output"
            for data, code in samples:
                with self.subTest(code=code, size=len(data)):
                    source.write_bytes(data)
                    with self.assertRaisesRegex(client_text.ClientTextError, "^" + code + "$"):
                        client_text.extract_client_text(
                            source, output, expected_sha256=digest(data), profile="map-config",
                        )
                    self.assertFalse(output.exists())

    def test_literal_map_config_asset_name_is_not_a_profile(self):
        with patch.object(client_text, "_checked_paths", side_effect=AssertionError("no path access")):
            with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_profile$"):
                client_text.extract_client_text(
                    "synthetic-source", "synthetic-output",
                    expected_sha256=client_text.EXPECTED_SOURCE_SHA256, profile="MapConfig",
                )


class MapRoutingProfileTests(unittest.TestCase):
    def test_map_routing_selects_exact_names_in_fixed_order_with_hashes_and_offsets(self):
        names = ("MapType", "ArbitraryAsset", "MapConfig") + client_text.ASSET_NAMES + ("MapData", "Destination")
        data, records = synthetic_source(names=names)
        assets = client_text.decode_textassets(data, profile="map-routing")
        self.assertEqual(tuple(asset.name for asset in assets), ("Destination", "MapType"))
        for asset in assets:
            self.assertEqual((asset.name_offset, asset.script_length_offset,
                              asset.script_offset, asset.script_size), records[asset.name])
            encoded = data[asset.script_offset:asset.script_offset + asset.script_size]
            self.assertEqual(asset.encoded_sha256, digest(encoded))
            self.assertEqual(asset.decoded_sha256, digest(asset.decoded_bytes))
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data)),
                         client_text.ASSET_NAMES)
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data, profile="map-data")),
                         ("MapData",))
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data, profile="map-config")),
                         ("MapConfig",))

    def test_map_routing_extract_is_inert_and_writes_two_numeric_files_with_provenance(self):
        texts = {"Destination": b"Destination = {}\nos.execute('synthetic forbidden command')\n",
                 "MapType": b"MapType = {}\nrequire('synthetic_missing_target')\n"}
        data, _ = synthetic_source(names=client_text.MAP_ROUTING_ASSET_NAMES, texts=texts)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "synthetic.cab", root / "new-output"
            source.write_bytes(data)
            with patch.object(subprocess, "Popen", side_effect=AssertionError("no process")), \
                    patch.object(socket, "socket", side_effect=AssertionError("no network")):
                counts = client_text.extract_client_text(
                    source, output, expected_sha256=digest(data), profile="map-routing",
                )
            self.assertEqual((counts.assets_written, counts.decoded_bytes),
                             (2, sum(map(len, texts.values()))))
            self.assertEqual(sorted(path.name for path in output.iterdir()),
                             ["asset00.lua.txt", "asset01.lua.txt", "manifest.json"])
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-routing")
            self.assertEqual(manifest["source"]["sha256"], digest(data))
            self.assertEqual([entry["source_name"] for entry in manifest["assets"]],
                             ["Destination", "MapType"])
            for index, entry in enumerate(manifest["assets"]):
                self.assertEqual(entry["output_file"], f"asset{index:02d}.lua.txt")
                self.assertEqual((output / entry["output_file"]).read_bytes(), texts[entry["source_name"]])
                self.assertEqual(entry["decoded_sha256"], digest(texts[entry["source_name"]]))
            self.assertEqual(source.read_bytes(), data)

    def test_missing_duplicate_and_malformed_either_routing_asset_fail_before_output(self):
        valid, records = synthetic_source(names=client_text.MAP_ROUTING_ASSET_NAMES)
        samples = []
        for name in client_text.MAP_ROUTING_ASSET_NAMES:
            missing, _ = synthetic_source(names=tuple(
                other for other in client_text.MAP_ROUTING_ASSET_NAMES if other != name))
            samples.append((name, missing, "missing_asset"))
            for text in (b"local duplicate = 1", b""):
                duplicate = bytearray(valid)
                _record(duplicate, name, text)
                samples.append((name, bytes(duplicate), "ambiguous_asset"))
            for text, code in ((b"private invalid text", "invalid_script_head"),
                               (b"local x = '\xff'", "invalid_script_utf8"),
                               (b"local x = '\0'", "script_contains_nul")):
                invalid, _ = synthetic_source(names=client_text.MAP_ROUTING_ASSET_NAMES, texts={name: text})
                samples.append((name, invalid, code))
            invalid = bytearray(valid)
            struct.pack_into("<I", invalid, records[name][1], 0)
            samples.append((name, bytes(invalid), "script_size_limit"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "synthetic.cab", root / "new-output"
            for name, data, code in samples:
                with self.subTest(name=name, code=code, size=len(data)):
                    source.write_bytes(data)
                    with self.assertRaisesRegex(client_text.ClientTextError, "^" + code + "$"):
                        client_text.extract_client_text(
                            source, output, expected_sha256=digest(data), profile="map-routing",
                        )
                    self.assertFalse(output.exists())

    def test_routing_asset_names_are_not_arbitrary_profiles(self):
        for profile in ("Destination", "MapType", "Destination,MapType"):
            with self.subTest(profile=profile), \
                    patch.object(client_text, "_checked_paths", side_effect=AssertionError("no path access")):
                with self.assertRaisesRegex(client_text.ClientTextError, "^invalid_profile$"):
                    client_text.extract_client_text(
                        "synthetic-source", "synthetic-output",
                        expected_sha256=client_text.EXPECTED_SOURCE_SHA256, profile=profile,
                    )


class MapDispatchProfileTests(unittest.TestCase):
    def test_dispatch_exact_selection_preserves_existing_profiles_and_inert_provenance(self):
        text = b"GameLuaCommand = {}\nos.execute('synthetic forbidden command')\n"
        profiles = {
            "map-commands": client_text.ASSET_NAMES, "map-data": ("MapData",),
            "map-config": ("MapConfig",), "map-routing": ("Destination", "MapType"),
            "map-dispatch": ("GameLuaCommand",),
        }
        names = tuple(name for selected in profiles.values() for name in selected) + ("ArbitraryAsset",)
        data, records = synthetic_source(names=names, texts={"GameLuaCommand": text})
        for profile, selected in profiles.items():
            with self.subTest(profile=profile):
                self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data, profile=profile)),
                                 selected)
        self.assertEqual(tuple(asset.name for asset in client_text.decode_textassets(data)),
                         client_text.ASSET_NAMES)
        asset, = client_text.decode_textassets(data, profile="map-dispatch")
        self.assertEqual((asset.name_offset, asset.script_length_offset, asset.script_offset, asset.script_size),
                         records["GameLuaCommand"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "synthetic.cab", root / "new-output"
            source.write_bytes(data)
            with patch.object(subprocess, "Popen", side_effect=AssertionError("no process")), \
                    patch.object(socket, "socket", side_effect=AssertionError("no network")):
                counts = client_text.extract_client_text(
                    source, output, expected_sha256=digest(data), profile="map-dispatch",
                )
            self.assertEqual((counts.assets_written, counts.decoded_bytes), (1, len(text)))
            self.assertEqual(sorted(path.name for path in output.iterdir()),
                             ["asset00.lua.txt", "manifest.json"])
            self.assertEqual((output / "asset00.lua.txt").read_bytes(), text)
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-dispatch")
            self.assertEqual(manifest["source"]["sha256"], digest(data))
            entry, = manifest["assets"]
            self.assertEqual((entry["source_name"], entry["output_file"]),
                             ("GameLuaCommand", "asset00.lua.txt"))
            self.assertEqual(entry["encoded_sha256"], asset.encoded_sha256)
            self.assertEqual(entry["decoded_sha256"], digest(text))
            self.assertEqual(source.read_bytes(), data)

    def test_missing_duplicate_and_invalid_dispatch_asset_fail_before_output(self):
        missing, _ = synthetic_source()
        valid, _ = synthetic_source(names=("GameLuaCommand",))
        invalid, _ = synthetic_source(names=("GameLuaCommand",),
                                      texts={"GameLuaCommand": b"private invalid text"})
        samples = [(missing, "missing_asset"), (invalid, "invalid_script_head")]
        for text in (b"local duplicate = 1", b""):
            duplicate = bytearray(valid)
            _record(duplicate, "GameLuaCommand", text)
            samples.append((bytes(duplicate), "ambiguous_asset"))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "synthetic.cab", root / "new-output"
            for data, code in samples:
                with self.subTest(code=code, size=len(data)):
                    source.write_bytes(data)
                    with self.assertRaisesRegex(client_text.ClientTextError, "^" + code + "$"):
                        client_text.extract_client_text(
                            source, output, expected_sha256=digest(data), profile="map-dispatch",
                        )
                    self.assertFalse(output.exists())


class ClientTextCliTests(unittest.TestCase):
    def run_main(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            result = client_text.main(arguments)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_cli_is_pinned_to_one_reviewed_source_hash(self):
        self.assertEqual(client_text.EXPECTED_SOURCE_SHA256,
                         "f16a5ff5f8ec16a2c9b43e969c14308bdeeef32ad59c4f0530150708daf7cc82")
        with patch.object(client_text, "extract_client_text", side_effect=AssertionError("no read")):
            code, stdout, stderr = self.run_main([
                "--input", "synthetic-private-source", "--expected-sha256", "0" * 64,
                "--output", "synthetic-private-output",
            ])
        self.assertEqual((code, stdout, stderr), (2, "", "client_text: unexpected_source_sha256\n"))

    def test_argument_errors_never_echo_paths_or_unrecognized_values(self):
        for arguments in ([], ["--synthetic-private-option", "synthetic-secret"],
                          ["--input", "synthetic-private-source"]):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_main(arguments),
                                 (2, "", "client_text: invalid_arguments\n"))

    def test_success_stdout_contains_only_counts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "private-source.cab", root / "private-output"
            data, records = synthetic_source()
            source.write_bytes(data)
            with patch.object(client_text, "EXPECTED_SOURCE_SHA256", digest(data)):
                code, stdout, stderr = self.run_main([
                    "--input", str(source), "--expected-sha256", digest(data),
                    "--output", str(output),
                ])
            self.assertEqual(code, 0)
            self.assertEqual(stderr, "")
            self.assertEqual(json.loads(stdout), {
                "assets_written": 6, "decoded_bytes": sum(record[3] for record in records.values()),
            })
            self.assertNotIn("private", stdout)
            self.assertNotIn("local", stdout)

    def test_cli_profile_selects_only_map_data_and_records_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "private-source.cab", root / "private-output"
            text = b"MapData = {}\n"
            data, _ = synthetic_source(names=("MapData",), texts={"MapData": text})
            source.write_bytes(data)
            with patch.object(client_text, "EXPECTED_SOURCE_SHA256", digest(data)):
                code, stdout, stderr = self.run_main([
                    "--input", str(source), "--expected-sha256", digest(data),
                    "--output", str(output), "--profile", "map-data",
                ])
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(json.loads(stdout), {"assets_written": 1, "decoded_bytes": len(text)})
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-data")
            self.assertEqual([entry["source_name"] for entry in manifest["assets"]], ["MapData"])

    def test_cli_rejects_arbitrary_asset_names_as_profiles_before_read(self):
        with patch.object(client_text, "extract_client_text", side_effect=AssertionError("no read")):
            self.assertEqual(self.run_main([
                "--input", "private-source", "--expected-sha256", client_text.EXPECTED_SOURCE_SHA256,
                "--output", "private-output", "--profile", "MapData",
            ]), (2, "", "client_text: invalid_arguments\n"))

    def test_cli_profile_selects_only_map_config_and_records_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "private-source.cab", root / "private-output"
            text = b"MapConfig = {}\n"
            data, _ = synthetic_source(names=("MapConfig",), texts={"MapConfig": text})
            source.write_bytes(data)
            with patch.object(client_text, "EXPECTED_SOURCE_SHA256", digest(data)):
                code, stdout, stderr = self.run_main([
                    "--input", str(source), "--expected-sha256", digest(data),
                    "--output", str(output), "--profile", "map-config",
                ])
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(json.loads(stdout), {"assets_written": 1, "decoded_bytes": len(text)})
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-config")
            self.assertEqual([entry["source_name"] for entry in manifest["assets"]], ["MapConfig"])

    def test_map_config_profile_cannot_override_the_cli_source_pin(self):
        with patch.object(client_text, "extract_client_text", side_effect=AssertionError("no read")):
            self.assertEqual(self.run_main([
                "--input", "private-source", "--expected-sha256", "0" * 64,
                "--output", "private-output", "--profile", "map-config",
            ]), (2, "", "client_text: unexpected_source_sha256\n"))

    def test_cli_map_routing_counts_and_provenance_preserve_fixed_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "private-source.cab", root / "private-output"
            data, records = synthetic_source(names=("MapType", "Destination"))
            source.write_bytes(data)
            with patch.object(client_text, "EXPECTED_SOURCE_SHA256", digest(data)):
                code, stdout, stderr = self.run_main([
                    "--input", str(source), "--expected-sha256", digest(data),
                    "--output", str(output), "--profile", "map-routing",
                ])
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(json.loads(stdout), {
                "assets_written": 2, "decoded_bytes": sum(record[3] for record in records.values()),
            })
            self.assertNotIn("private", stdout)
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-routing")
            self.assertEqual(manifest["source"]["sha256"], digest(data))
            self.assertEqual([entry["source_name"] for entry in manifest["assets"]],
                             ["Destination", "MapType"])

    def test_routing_and_dispatch_profiles_cannot_override_the_cli_source_pin(self):
        for profile in ("map-routing", "map-dispatch"):
            with self.subTest(profile=profile), \
                    patch.object(client_text, "extract_client_text", side_effect=AssertionError("no read")):
                self.assertEqual(self.run_main([
                    "--input", "private-source", "--expected-sha256", "0" * 64,
                    "--output", "private-output", "--profile", profile,
                ]), (2, "", "client_text: unexpected_source_sha256\n"))

    def test_cli_map_dispatch_counts_and_fixed_profile_provenance(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, output = root / "private-source.cab", root / "private-output"
            data, records = synthetic_source(names=("GameLuaCommand",))
            source.write_bytes(data)
            with patch.object(client_text, "EXPECTED_SOURCE_SHA256", digest(data)):
                code, stdout, stderr = self.run_main([
                    "--input", str(source), "--expected-sha256", digest(data),
                    "--output", str(output), "--profile", "map-dispatch",
                ])
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(json.loads(stdout), {
                "assets_written": 1, "decoded_bytes": records["GameLuaCommand"][3],
            })
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["profile"], "map-dispatch")
            self.assertEqual([entry["source_name"] for entry in manifest["assets"]], ["GameLuaCommand"])
        with patch.object(client_text, "extract_client_text", side_effect=AssertionError("no read")):
            self.assertEqual(self.run_main([
                "--input", "private-source", "--expected-sha256", client_text.EXPECTED_SOURCE_SHA256,
                "--output", "private-output", "--profile", "GameLuaCommand",
            ]), (2, "", "client_text: invalid_arguments\n"))

    def test_map_data_profile_cannot_override_the_cli_source_pin(self):
        with patch.object(client_text, "extract_client_text", side_effect=AssertionError("no read")):
            self.assertEqual(self.run_main([
                "--input", "private-source", "--expected-sha256", "0" * 64,
                "--output", "private-output", "--profile", "map-data",
            ]), (2, "", "client_text: unexpected_source_sha256\n"))

    def test_import_has_no_filesystem_process_or_network_side_effects(self):
        with patch.object(Path, "open", side_effect=AssertionError("no file read")), \
                patch.object(Path, "mkdir", side_effect=AssertionError("no mkdir")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("no process")), \
                patch.object(socket, "socket", side_effect=AssertionError("no network")):
            importlib.reload(client_text)


if __name__ == "__main__":
    unittest.main()
