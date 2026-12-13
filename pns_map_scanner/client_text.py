"""Read fixed selected XOR-5d TextAssets as data, without loading client code.

The CLI is pinned to one reviewed source digest.  The byte decoder and the
verified-file API are separate so that tests need only synthetic inputs.
Importing this module does not read files or create output.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys


ASSET_NAMES = (
    "CommandCenter", "CityData", "MapCommand", "WorldMapController",
    "WorldmapCommand", "PlayerData",
)
MAP_DATA_ASSET_NAMES = ("MapData",)
MAP_CONFIG_ASSET_NAMES = ("MapConfig",)
MAP_ROUTING_ASSET_NAMES = ("Destination", "MapType")
MAP_DISPATCH_ASSET_NAMES = ("GameLuaCommand",)
PROFILE_NAMES = ("map-commands", "map-data", "map-config", "map-routing", "map-dispatch")
EXPECTED_SOURCE_SHA256 = (
    "f16a5ff5f8ec16a2c9b43e969c14308bdeeef32ad59c4f0530150708daf7cc82"
)
MAX_INPUT_BYTES = 64 * 1024**2
MAX_SCRIPT_BYTES = 2 * 1024**2
MAX_TOTAL_DECODED_BYTES = 16 * 1024**2
XOR_BYTE = 0x5D
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")


class ClientTextError(ValueError):
    """A static diagnostic code, never a path or a fragment of client text."""


@dataclass(frozen=True, slots=True)
class DecodedTextAsset:
    name: str
    name_offset: int
    script_length_offset: int
    script_offset: int
    script_size: int
    encoded_sha256: str
    decoded_sha256: str
    decoded_bytes: bytes = field(repr=False)

    @property
    def text(self) -> str:
        return self.decoded_bytes.decode("utf-8")


@dataclass(frozen=True, slots=True)
class ExtractionCounts:
    assets_written: int
    decoded_bytes: int


def _asset_names_for_profile(profile: str) -> tuple[str, ...]:
    if type(profile) is not str:
        raise ClientTextError("invalid_profile")
    if profile == "map-commands":
        return ASSET_NAMES
    if profile == "map-data":
        return MAP_DATA_ASSET_NAMES
    if profile == "map-config":
        return MAP_CONFIG_ASSET_NAMES
    if profile == "map-routing":
        return MAP_ROUTING_ASSET_NAMES
    if profile == "map-dispatch":
        return MAP_DISPATCH_ASSET_NAMES
    raise ClientTextError("invalid_profile")


def _unique_name_offset(data: bytes, name: str) -> int:
    key = name.encode("ascii")
    position = 0
    found = None
    while True:
        position = data.find(key, position)
        if position < 0:
            break
        if position >= 4 and struct.unpack_from("<I", data, position - 4)[0] == len(key):
            if found is not None:
                raise ClientTextError("ambiguous_asset")
            found = position
        position += 1
    if found is None:
        raise ClientTextError("missing_asset")
    return found


def decode_textassets(
    data: bytes, *, profile: str = "map-commands",
) -> tuple[DecodedTextAsset, ...]:
    """Validate every record in one fixed profile and return inert text.

    Only exact length-prefixed allowlisted names are candidates.  Length
    alignment is absolute from the input start, as in the reviewed format.
    This is a bounded selection reader, not a general Unity asset parser.
    """
    asset_names = _asset_names_for_profile(profile)
    if type(data) is not bytes:
        raise ClientTextError("invalid_input_type")
    if not data or len(data) > MAX_INPUT_BYTES:
        raise ClientTextError("input_size_limit")

    records = []
    total = 0
    for name in asset_names:
        name_offset = _unique_name_offset(data, name)
        length_offset = (name_offset + len(name) + 3) & ~3
        if length_offset + 4 > len(data):
            raise ClientTextError("truncated_script_length")
        size = struct.unpack_from("<I", data, length_offset)[0]
        start = length_offset + 4
        if not 1 <= size <= MAX_SCRIPT_BYTES:
            raise ClientTextError("script_size_limit")
        if size > len(data) - start:
            raise ClientTextError("truncated_script")
        total += size
        if total > MAX_TOTAL_DECODED_BYTES:
            raise ClientTextError("decoded_size_limit")
        records.append((name, name_offset, length_offset, start, size))

    spans = sorted((position - 4, start + size)
                   for _name, position, _length, start, size in records)
    if any(left[1] > right[0] for left, right in zip(spans, spans[1:])):
        raise ClientTextError("overlapping_assets")

    assets = []
    for name, position, length_offset, start, size in records:
        encoded = data[start:start + size]
        decoded = bytes(value ^ XOR_BYTE for value in encoded)
        try:
            text = decoded.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise ClientTextError("invalid_script_utf8") from None
        if "\0" in text:
            raise ClientTextError("script_contains_nul")
        if not text.lstrip().startswith(("local ", "--", "module(", "require(", name + " =")):
            raise ClientTextError("invalid_script_head")
        assets.append(DecodedTextAsset(
            name, position, length_offset, start, size,
            hashlib.sha256(encoded).hexdigest(),
            hashlib.sha256(decoded).hexdigest(), decoded,
        ))
    return tuple(assets)


def _checked_paths(input_path: str | os.PathLike, output_path: str | os.PathLike):
    try:
        source = Path(input_path).resolve(strict=True)
        requested_output = Path(output_path).absolute()
        # lexists also rejects a dangling symlink, before any source read.
        if os.path.lexists(requested_output):
            raise ClientTextError("output_exists")
        parent = requested_output.parent.resolve(strict=True)
        if not parent.is_dir():
            raise ClientTextError("invalid_output_parent")
        output = parent / requested_output.name
        if output == source or source in output.parents:
            raise ClientTextError("input_output_collision")
        if os.path.lexists(output):
            raise ClientTextError("output_exists")
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        if isinstance(error, ClientTextError):
            raise
        raise ClientTextError("invalid_paths") from None
    return source, output


def extract_client_text(
    input_path: str | os.PathLike,
    output_path: str | os.PathLike,
    *,
    expected_sha256: str,
    profile: str = "map-commands",
) -> ExtractionCounts:
    """Read rb-only, verify before parsing, then create one new output dir.

    All input validation completes before mkdir.  Output uses exclusive
    writes with fixed numeric filenames and never overwrites an existing
    path.  A filesystem failure may leave a partial new output directory.
    """
    _asset_names_for_profile(profile)
    if type(expected_sha256) is not str or not _SHA256_PATTERN.fullmatch(expected_sha256):
        raise ClientTextError("invalid_expected_sha256")
    source, output = _checked_paths(input_path, output_path)
    try:
        with source.open("rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ClientTextError("invalid_source_file")
            data = handle.read(MAX_INPUT_BYTES + 1)
    except OSError:
        raise ClientTextError("input_read_failed") from None
    if not data or len(data) > MAX_INPUT_BYTES:
        raise ClientTextError("input_size_limit")
    source_hash = hashlib.sha256(data).hexdigest()
    if source_hash != expected_sha256:
        raise ClientTextError("source_hash_mismatch")
    assets = decode_textassets(data, profile=profile)

    filenames = tuple(f"asset{index:02d}.lua.txt" for index in range(len(assets)))
    manifest = {
        "format": "xor5d-selected-textassets-v1",
        "profile": profile,
        "source": {
            "file_name": source.name,
            "resolved_path": str(source),
            "sha256": source_hash,
            "size": len(data),
        },
        "xor_byte": XOR_BYTE,
        "assets": [{
            "source_name": asset.name,
            "output_file": filename,
            "name_length_offset": asset.name_offset - 4,
            "name_offset": asset.name_offset,
            "script_length_offset": asset.script_length_offset,
            "script_offset": asset.script_offset,
            "script_size": asset.script_size,
            "encoded_sha256": asset.encoded_sha256,
            "decoded_sha256": asset.decoded_sha256,
        } for asset, filename in zip(assets, filenames)],
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=True, indent=2) + "\n").encode("utf-8")
    try:
        output.mkdir()
    except FileExistsError:
        raise ClientTextError("output_exists") from None
    except OSError:
        raise ClientTextError("output_create_failed") from None
    try:
        for asset, filename in zip(assets, filenames):
            with (output / filename).open("xb") as handle:
                handle.write(asset.decoded_bytes)
        with (output / "manifest.json").open("xb") as handle:
            handle.write(manifest_bytes)
    except OSError:
        raise ClientTextError("output_write_failed") from None
    return ExtractionCounts(len(assets), sum(asset.script_size for asset in assets))


class _StaticArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        raise ClientTextError("invalid_arguments")


def main(argv: list[str] | None = None) -> int:
    parser = _StaticArgumentParser(description="Read a fixed profile of pinned client TextAssets as inert text.")
    parser.add_argument("--input", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--profile", choices=PROFILE_NAMES, default="map-commands")
    try:
        args = parser.parse_args(argv)
        if args.expected_sha256 != EXPECTED_SOURCE_SHA256:
            raise ClientTextError("unexpected_source_sha256")
        counts = extract_client_text(
            args.input, args.output, expected_sha256=args.expected_sha256, profile=args.profile,
        )
    except ClientTextError as error:
        sys.stderr.write(f"client_text: {error}\n")
        return 2
    sys.stdout.write(json.dumps({
        "assets_written": counts.assets_written,
        "decoded_bytes": counts.decoded_bytes,
    }, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
