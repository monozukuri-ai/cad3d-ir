"""Bodies a SOLIDWORKS part stores as Parasolid transmit streams.

The adapter shows a part through the triangles SOLIDWORKS saved for its own
display. A part saved without them still carries its bodies: the Parasolid
partition of each configuration in ``Contents/Config-<n>-Partition`` and the
bodies that single features own in ``Config-<n>-FeatureBodies/LocalBodies``.
This module returns those transmit streams as bytes, for a Parasolid reader
such as ``cad3d-ir-parasolid``. It decodes nothing of the B-Rep.

A transmit stream is stored in a block::

    u32   length of the rest of the block
    16    signature
    ...   one or more parts, each
            u32   length of the inflated part
            u32   length of the zlib member
            ...   the zlib member
    8     trailer

The parts of a block, inflated and joined, are one transmit stream. A small
body is one part; a large one is cut into parts of at most 1 MiB.

A partition stream is a run of such blocks: the partition, which holds the
bodies of the configuration as last rebuilt, and usually the deltas of that
partition, which hold no bodies of their own. A feature-body stream names its
features and holds one block for each. Blocks are found by their signature
and taken only when every length agrees: the parts fill the block up to its
trailer, every member inflates to its stated length, and the joined stream
starts with ``PS\\0\\0``.
"""

from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import sldkit

from cad3d_ir_sldprt.errors import SldprtReadError

BLOCK_SIGNATURE = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
TRANSMIT_SIGNATURE = b"PS\x00\x00"
DEFAULT_MAX_BYTES = 256 * 1024 * 1024

_PARTITION_RE = re.compile(r"^Contents/Config-(\d{1,6})-Partition$")
_FEATURE_BODIES_RE = re.compile(r"^Config-(\d{1,6})-FeatureBodies/LocalBodies$")
_SCHEMA_RE = re.compile(rb"SCH_\d{1,9}_\d{1,7}(?:_\d{1,7})?")
# A part is two lengths and a member; a trailer closes the block.
_PART_HEAD = 8
_TRAILER = 8


@dataclass(frozen=True, slots=True)
class StoredBodyStream:
    """One Parasolid transmit stream of a part, as stored.

    ``origin`` is ``partition`` (the bodies of a configuration) or
    ``feature_bodies`` (bodies owned by single features, as they were before
    later features changed them). ``kind`` is ``partition``, ``deltas`` or
    ``bodies``, from the description in the transmit header; deltas hold no
    bodies. ``schema`` is the ``SCH_...`` token of the header.
    """

    stream_path: str
    origin: str
    configuration: int
    block: int
    kind: str
    schema: str | None
    data: bytes

    @property
    def holds_bodies(self) -> bool:
        return self.kind != "deltas"


def transmit_kind(data: bytes) -> str:
    """``partition``, ``deltas`` or ``bodies``, from the transmit description."""
    if len(data) < 6:
        return "bodies"
    (length,) = struct.unpack_from(">H", data, 4)
    description = data[6 : 6 + length]
    if b"(partition)" in description:
        return "partition"
    if b"(deltas)" in description:
        return "deltas"
    return "bodies"


def transmit_schema(data: bytes) -> str | None:
    found = _SCHEMA_RE.search(data[:1024])
    return found.group(0).decode("ascii") if found else None


def unwrap_blocks(payload: bytes, *, max_bytes: int = DEFAULT_MAX_BYTES) -> list[bytes]:
    """The transmit streams of the blocks in one stored stream, in stored order.

    A block whose lengths disagree, one of whose members does not inflate to
    its stated length or whose content is not a transmit stream is left out.
    ``max_bytes`` bounds what is inflated in total, the parts of blocks that
    are then left out included; a block past it is left out as well.
    """
    return _unwrap(payload, max_bytes)[0]


def _unwrap(payload: bytes, budget: int) -> tuple[list[bytes], int]:
    """The transmit streams of ``payload`` and the number of bytes inflated."""
    streams: list[bytes] = []
    spent = 0
    search = 0
    while True:
        at = payload.find(BLOCK_SIGNATURE, search)
        if at < 0:
            return streams, spent
        search = at + len(BLOCK_SIGNATURE)
        if at < 4:
            continue
        (length,) = struct.unpack_from("<I", payload, at - 4)
        end = at + length
        if end > len(payload):
            continue
        data, inflated = _block_stream(payload, search, end - _TRAILER, budget - spent)
        spent += inflated
        if data is None:
            continue
        streams.append(data)
        search = end


def _block_stream(
    payload: bytes, begin: int, end: int, budget: int
) -> tuple[bytes | None, int]:
    """The joined parts between ``begin`` and ``end`` and the bytes inflated.

    The stream is None when the parts do not fit. What was inflated before
    that counts all the same: a member that fails at its end has cost as much
    as one that is kept.
    """
    parts: list[bytes] = []
    size = 0
    at = begin
    while at < end:
        if at + _PART_HEAD > end:
            return None, size
        inflated, stored = struct.unpack_from("<II", payload, at)
        at += _PART_HEAD
        if stored == 0 or at + stored > end or inflated > budget - size:
            return None, size
        inflater = zlib.decompressobj()
        try:
            part = inflater.decompress(payload[at : at + stored], inflated + 1)
        except zlib.error:
            # How far the member went is not known; its stated length bounds it.
            return None, size + inflated
        if len(part) != inflated or not inflater.eof or inflater.unused_data:
            return None, size + min(len(part), inflated)
        parts.append(part)
        size += inflated
        at += stored
    data = b"".join(parts)
    if not data.startswith(TRANSMIT_SIGNATURE):
        return None, size
    return data, size


def read_stored_body_streams(
    path: Path | str,
    *,
    limit_profile: str = "service",
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> list[StoredBodyStream]:
    """Every Parasolid transmit stream a SOLIDWORKS part stores.

    Partitions come first, by configuration, then feature bodies. The list is
    empty for a source that stores none: an assembly, a drawing, a part
    without bodies, a file that is not a SOLIDWORKS document. A path that is
    not a file, and a source sldkit fails on, raise ``SldprtReadError``.
    """
    source_path = Path(path)
    if not source_path.is_file():
        raise SldprtReadError(f"SOLIDWORKS source is not a file: {source_path}")
    try:
        inventory = sldkit.inspect_file(source_path, profile=limit_profile).inventory
    except sldkit.SldkitError as exc:
        raise SldprtReadError(f"sldkit could not read {source_path}: {exc}") from exc
    if inventory is None:
        return []
    found: list[StoredBodyStream] = []
    remaining = max_bytes
    for entry in inventory.entries:
        stream_path = "/".join(part for part in (entry.path or "").split("/") if part)
        origin = "partition"
        match = _PARTITION_RE.match(stream_path)
        if match is None:
            origin = "feature_bodies"
            match = _FEATURE_BODIES_RE.match(stream_path)
        if match is None or not entry.stored_size:
            continue
        try:
            extraction = sldkit.extract_file(
                source_path, entry.id, profile=limit_profile
            )
        except sldkit.SldkitError:
            continue
        payload = bytes(extraction.data or b"")
        streams, spent = _unwrap(payload, remaining)
        remaining -= spent
        for block, data in enumerate(streams):
            found.append(
                StoredBodyStream(
                    stream_path=stream_path,
                    origin=origin,
                    configuration=int(match.group(1)),
                    block=block,
                    kind=transmit_kind(data),
                    schema=transmit_schema(data),
                    data=data,
                )
            )
    found.sort(
        key=lambda item: (item.origin != "partition", item.configuration, item.block)
    )
    return found


def stored_body_candidates(streams: list[StoredBodyStream]) -> list[StoredBodyStream]:
    """The streams that can hold the bodies to show, most complete first.

    The partition of a configuration is the part as it was last rebuilt, so
    partitions lead, lowest configuration first. Feature bodies follow: they
    are what remains when the partition is empty, and they are the bodies of
    single features, before later features changed them. Deltas are left out.
    """
    return [stream for stream in streams if stream.holds_bodies]
