from __future__ import annotations

import struct
import zlib
from pathlib import Path

import pytest

from cad3d_ir_sldprt import (
    SldprtReadError,
    StoredBodyStream,
    read_stored_body_streams,
    stored_body_candidates,
)
from cad3d_ir_sldprt.stored_bodies import (
    BLOCK_SIGNATURE,
    transmit_kind,
    transmit_schema,
    unwrap_blocks,
)
from tests.synthetic import mfc_string, modern_frame, synthetic_document

SCHEMA = "SCH_3701250_37102_13006"


def transmit(description: str, *, schema: str = SCHEMA, body: bytes = b"") -> bytes:
    """A stream with the framing of a Parasolid transmit stream and no B-Rep."""
    text = description.encode("ascii")
    token = schema.encode("ascii")
    return b"".join(
        (
            b"PS\x00\x00",
            struct.pack(">H", len(text)),
            text,
            b"\x00\x00",
            struct.pack(">H", len(token)),
            token,
            body,
        )
    )


def block(
    stream: bytes, *, inflated: int | None = None, stored: int | None = None
) -> bytes:
    member = zlib.compress(stream)
    return b"".join(
        (
            struct.pack("<I", len(BLOCK_SIGNATURE) + 8 + len(member) + 8),
            BLOCK_SIGNATURE,
            struct.pack(
                "<II",
                len(stream) if inflated is None else inflated,
                len(member) if stored is None else stored,
            ),
            member,
            bytes(8),
        )
    )


def block_of_parts(stream: bytes, size: int, *, slack: bytes = b"") -> bytes:
    """A block that stores ``stream`` cut into parts of ``size`` bytes."""
    parts = b""
    for start in range(0, len(stream), size):
        piece = stream[start : start + size]
        member = zlib.compress(piece)
        parts += struct.pack("<II", len(piece), len(member)) + member
    parts += slack
    return b"".join(
        (
            struct.pack("<I", len(BLOCK_SIGNATURE) + len(parts) + 8),
            BLOCK_SIGNATURE,
            parts,
            bytes(8),
        )
    )


PARTITION = transmit(": TRANSMIT FILE (partition) created by modeller version 3701250")
DELTAS = transmit(": TRANSMIT FILE (deltas) created by modeller version 3701250")
FEATURE = transmit(
    ": TRANSMIT FILE created by modeller version 3701250", body=bytes(range(200))
)


def feature_bodies(*streams: bytes) -> bytes:
    """``LocalBodies``: a count, then a name and a block for each feature."""
    payload = struct.pack("<I", len(streams))
    for index, stream in enumerate(streams, start=1):
        payload += mfc_string(f"Imported{index}") + struct.pack("<3I", 49, 65536, 0)
        payload += block(stream)
    return payload


def part(tmp_path: Path, *frames: tuple[str, bytes]) -> Path:
    path = tmp_path / "part.SLDPRT"
    path.write_bytes(
        synthetic_document(display=False)
        + b"".join(modern_frame(name, payload) for name, payload in frames)
    )
    return path


def test_partitions_come_first_then_feature_bodies(tmp_path: Path) -> None:
    second = transmit(
        ": TRANSMIT FILE (partition) created by modeller version 3701250",
        body=b"second configuration",
    )
    path = part(
        tmp_path,
        ("Config-0-FeatureBodies/LocalBodies", feature_bodies(FEATURE)),
        ("Contents/Config-1-Partition", block(second)),
        ("Contents/Config-0-Partition", block(PARTITION) + block(DELTAS)),
        # Not a stream of bodies: the name only resembles one.
        ("Contents/Config-0-GhostPartition", block(PARTITION)),
    )
    streams = read_stored_body_streams(path)
    assert [
        (item.origin, item.configuration, item.block, item.kind) for item in streams
    ] == [
        ("partition", 0, 0, "partition"),
        ("partition", 0, 1, "deltas"),
        ("partition", 1, 0, "partition"),
        ("feature_bodies", 0, 0, "bodies"),
    ]
    assert [item.data for item in streams] == [PARTITION, DELTAS, second, FEATURE]
    assert streams[0].stream_path == "Contents/Config-0-Partition"
    assert streams[3].stream_path == "Config-0-FeatureBodies/LocalBodies"
    assert {item.schema for item in streams} == {SCHEMA}
    assert isinstance(streams[0], StoredBodyStream)
    # Deltas hold no bodies; the partition of the lowest configuration leads.
    assert [item.data for item in stored_body_candidates(streams)] == [
        PARTITION,
        second,
        FEATURE,
    ]


def test_feature_bodies_hold_one_block_for_each_feature(tmp_path: Path) -> None:
    other = transmit(
        ": TRANSMIT FILE created by modeller version 3701250", body=b"other"
    )
    path = part(
        tmp_path, ("Config-0-FeatureBodies/LocalBodies", feature_bodies(FEATURE, other))
    )
    streams = read_stored_body_streams(path)
    assert [(item.block, item.kind, item.data) for item in streams] == [
        (0, "bodies", FEATURE),
        (1, "bodies", other),
    ]


def test_a_part_without_stored_bodies_gives_nothing(tmp_path: Path) -> None:
    path = tmp_path / "part.SLDPRT"
    path.write_bytes(synthetic_document())
    assert read_stored_body_streams(path) == []
    assert stored_body_candidates([]) == []


def test_a_missing_file_is_reported_and_a_foreign_file_stores_nothing(
    tmp_path: Path,
) -> None:
    with pytest.raises(SldprtReadError):
        read_stored_body_streams(tmp_path / "missing.SLDPRT")
    foreign = tmp_path / "notes.SLDPRT"
    foreign.write_bytes(b"hello world" * 40)
    assert read_stored_body_streams(foreign) == []


def test_only_blocks_whose_lengths_agree_are_taken() -> None:
    good = block(PARTITION)
    assert unwrap_blocks(good) == [PARTITION]
    assert unwrap_blocks(b"\x00" * 7 + good + b"tail" + block(DELTAS)) == [
        PARTITION,
        DELTAS,
    ]
    member = zlib.compress(PARTITION)
    for name, payload in {
        "inflated length too long": block(PARTITION, inflated=len(PARTITION) + 1),
        "inflated length too short": block(PARTITION, inflated=len(PARTITION) - 1),
        "member longer than stated": block(PARTITION, stored=len(member) - 1),
        "member shorter than stated": block(PARTITION, stored=len(member) + 1),
        "member past the end": good[:-12],
        "no length before the signature": good[4:],
        "not a transmit stream": block(b"XX\x00\x00" + PARTITION[4:]),
        "not a zlib member": good[:28] + bytes(len(good) - 28),
        "signature only": BLOCK_SIGNATURE,
    }.items():
        assert unwrap_blocks(payload) == [], name
    # The block length has to cover the member.
    short = struct.pack("<I", 8) + good[4:]
    assert unwrap_blocks(short) == []


def test_a_large_stream_is_stored_in_parts(tmp_path: Path) -> None:
    large = transmit(
        ": TRANSMIT FILE (partition) created by modeller version 3701250",
        body=bytes(range(256)) * 20,
    )
    stored = block_of_parts(large, 1000)
    assert stored.count(b"\x78\x9c") >= 6  # several zlib members in one block
    assert unwrap_blocks(stored) == [large]
    assert unwrap_blocks(stored + block(DELTAS)) == [large, DELTAS]
    path = part(tmp_path, ("Contents/Config-0-Partition", stored + block(DELTAS)))
    streams = read_stored_body_streams(path)
    assert [(item.block, item.kind, item.data) for item in streams] == [
        (0, "partition", large),
        (1, "deltas", DELTAS),
    ]
    # Every part has to fit: nothing is taken from a block that does not add up.
    first = len(BLOCK_SIGNATURE) + 4
    for name, payload in {
        "a part is cut off": stored[:-40] + bytes(8),
        "bytes between the last part and the trailer": block_of_parts(
            large, 1000, slack=b"\x00" * 3
        ),
        "a later part does not inflate": stored[: first + 700]
        + bytes(60)
        + stored[first + 760 :],
        "the block is longer than its parts": struct.pack("<I", len(stored) + 4)
        + stored[4:]
        + bytes(8),
    }.items():
        assert unwrap_blocks(payload) == [], name
    # The bound counts all the parts of a block.
    assert unwrap_blocks(stored, max_bytes=len(large)) == [large]
    assert unwrap_blocks(stored, max_bytes=len(large) - 1) == []


def test_the_total_that_is_inflated_is_bounded() -> None:
    payload = block(PARTITION) + block(DELTAS)
    assert unwrap_blocks(payload, max_bytes=len(PARTITION)) == [PARTITION]
    assert unwrap_blocks(payload, max_bytes=len(PARTITION) - 1) == [DELTAS]
    assert unwrap_blocks(payload, max_bytes=0) == []


def test_blocks_that_are_left_out_count_towards_the_bound(tmp_path: Path) -> None:
    large = transmit(
        ": TRANSMIT FILE (partition) created by modeller version 3701250",
        body=bytes(3000),
    )
    # Inflates to 4004 bytes and is then left out: not a transmit stream.
    junk = block(b"XX\x00\x00" + bytes(4000))
    payload = junk * 3 + block(large)
    assert unwrap_blocks(payload, max_bytes=5 * 4004) == [large]
    # Two of them use 8008 of 10000 bytes; the stream no longer fits.
    assert unwrap_blocks(payload, max_bytes=10000) == []
    # A member that fails at its checksum has been inflated as well.
    broken = bytearray(block(b"PS\x00\x00" + bytes(4000)))
    broken[-9] ^= 0xFF
    assert unwrap_blocks(bytes(broken) * 3 + block(large), max_bytes=10000) == []
    # The bound holds across the streams of a part.
    path = part(
        tmp_path,
        ("Contents/Config-0-Partition", junk * 3),
        ("Contents/Config-1-Partition", block(large)),
    )
    found = read_stored_body_streams(path, max_bytes=5 * 4004)
    assert [item.data for item in found] == [large]
    assert read_stored_body_streams(path, max_bytes=10000) == []


def test_kind_and_schema_come_from_the_transmit_header() -> None:
    assert transmit_kind(PARTITION) == "partition"
    assert transmit_kind(DELTAS) == "deltas"
    assert transmit_kind(FEATURE) == "bodies"
    assert transmit_kind(b"PS\x00\x00") == "bodies"
    assert transmit_schema(FEATURE) == SCHEMA
    assert transmit_schema(transmit("x", schema="SCH_1800141_18007")) == (
        "SCH_1800141_18007"
    )
    assert transmit_schema(b"PS\x00\x00" + bytes(64)) is None
