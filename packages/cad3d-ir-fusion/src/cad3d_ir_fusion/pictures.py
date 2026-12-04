"""Canvases of a Fusion design as textured rectangles of a display GLB.

A canvas is an image that the design places on a plane of a component: a
reference picture, or the copper and silkscreen artwork that a board design
carries on its two sides. It is not geometry.

The package keeps the two apart. Its visualization GLB holds the bodies only,
so a consumer of the meshes (an export, a projection) never meets a picture.
The image files are resources of the package, and ``metadata["pictures"]``
lists each place a shown component puts one::

    {"name": "Board Top", "resource_id": "resource-picture-0-...",
     "occurrence_path": ["occurrence-..."], "opacity": 1.0,
     "corners": [[x, y, z], [x, y, z], [x, y, z], [x, y, z]]}

``corners`` are the lower left, lower right, upper left and upper right corner
of the image in the frame of the component (millimetres). ``occurrence_path``
holds the occurrence IDs from the root design to that component, empty for the
root component itself.

:func:`show_pictures` returns a copy of the visualization GLB for display, with
each picture as a rectangle that carries the image as an unlit texture. The
nodes it adds are marked with ``extras.picture``.
"""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

Vec3 = tuple[float, float, float]

#: Images outside these limits are left out; a browser decodes every pixel.
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 32_000_000
MAX_IMAGE_SIDE = 16_384

#: How far a picture is drawn in front of its plane (millimetres). A canvas
#: often lies exactly on the face it decorates.
LIFT_MM = 0.01

_PNG = b"\x89PNG\r\n\x1a\n"
_ARRAY_BUFFER, _ELEMENT_ARRAY_BUFFER = 34962, 34963
_FLOAT, _UNSIGNED_SHORT = 5126, 5123
_UNLIT = "KHR_materials_unlit"


@dataclass(frozen=True, slots=True)
class ImageInfo:
    media_type: str
    width: int
    height: int
    #: The image can make parts of the picture transparent.
    alpha: bool


def image_info(data: bytes) -> ImageInfo | None:
    """Kind and size of a PNG or JPEG image; ``None`` for anything else."""
    if data[:8] == _PNG and data[12:16] == b"IHDR" and len(data) >= 33:
        width, height = struct.unpack_from(">II", data, 16)
        alpha = data[25] in (4, 6)
        # A palette or greyscale image is transparent through a tRNS chunk,
        # which comes before the first image data.
        at = 8
        while not alpha and at + 8 <= len(data):
            (length,) = struct.unpack_from(">I", data, at)
            kind = data[at + 4 : at + 8]
            if kind == b"tRNS":
                alpha = True
            if kind in (b"IDAT", b"IEND"):
                break
            at += 12 + length
        return ImageInfo("image/png", width, height, alpha)
    if data[:2] == b"\xff\xd8":
        at = 2
        while at + 4 <= len(data):
            if data[at] != 0xFF:
                return None
            marker = data[at + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                at += 2
                continue
            (length,) = struct.unpack_from(">H", data, at + 2)
            # Start-of-frame markers carry the size; C4, C8 and CC do not.
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                if at + 9 > len(data):
                    return None
                height, width = struct.unpack_from(">HH", data, at + 5)
                return ImageInfo("image/jpeg", width, height, False)
            if length < 2:
                return None
            at += 2 + length
    return None


def image_problem(data: bytes, info: ImageInfo | None) -> str | None:
    """Why an image is not placed, or ``None`` when it can be."""
    if info is None:
        return "the image is neither PNG nor JPEG"
    if len(data) > MAX_IMAGE_BYTES:
        return f"the image file is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MB"
    if info.width < 1 or info.height < 1:
        return "the image has no size"
    if (
        max(info.width, info.height) > MAX_IMAGE_SIDE
        or info.width * info.height > MAX_IMAGE_PIXELS
    ):
        return f"the image is {info.width} x {info.height} pixels"
    return None


@dataclass(frozen=True, slots=True)
class Picture:
    """One placed canvas, in the frame of the node it hangs under (millimetres)."""

    name: str
    #: ``extras.id`` of the occurrence nodes from the root to the node that
    #: carries the picture; empty for the root component.
    path: tuple[str, ...]
    #: Lower left, lower right, upper left and upper right corner. The image
    #: fills the rectangle: its left edge at the first and third corner.
    corners: tuple[Vec3, Vec3, Vec3, Vec3]
    image: bytes
    info: ImageInfo
    opacity: float = 1.0


def package_pictures(
    package: Any, read: Callable[[str], bytes | None]
) -> list[Picture]:
    """The pictures that a package of this adapter lists.

    ``read`` gives the bytes of a resource by its ID, or ``None``. An entry
    that does not have the documented form, or whose image cannot be placed,
    is left out.
    """
    listed = (getattr(package, "metadata", None) or {}).get("pictures")
    if not isinstance(listed, list):
        return []
    images: dict[str, tuple[bytes, ImageInfo] | None] = {}
    found: list[Picture] = []
    for entry in listed:
        if not isinstance(entry, dict):
            continue
        resource_id = entry.get("resource_id")
        path = entry.get("occurrence_path")
        corners = entry.get("corners")
        opacity = entry.get("opacity", 1.0)
        if (
            not isinstance(resource_id, str)
            or not isinstance(path, list)
            or not all(isinstance(item, str) for item in path)
            or not isinstance(corners, list)
            or len(corners) != 4
            or not all(
                isinstance(corner, list)
                and len(corner) == 3
                and all(_finite(value) for value in corner)
                for corner in corners
            )
            or not _finite(opacity)
        ):
            continue
        if resource_id not in images:
            data = read(resource_id)
            info = None if data is None else image_info(data)
            images[resource_id] = (
                None
                if data is None or info is None or image_problem(data, info)
                else (bytes(data), info)
            )
        image = images[resource_id]
        if image is None:
            continue
        found.append(
            Picture(
                name=str(entry.get("name") or "picture"),
                path=tuple(path),
                corners=tuple(  # type: ignore[arg-type]
                    (float(corner[0]), float(corner[1]), float(corner[2]))
                    for corner in corners
                ),
                image=image[0],
                info=image[1],
                opacity=float(opacity),
            )
        )
    return found


def show_pictures(
    payload: bytes, package: Any, read: Callable[[str], bytes | None]
) -> tuple[bytes, int]:
    """The visualization GLB of a package with its pictures, for display.

    Returns the GLB and the number of pictures in it; the GLB is ``payload``
    itself when the package lists none.
    """
    return add_pictures(payload, package_pictures(package, read))


def _finite(value: Any) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _normal(corners: tuple[Vec3, Vec3, Vec3, Vec3]) -> Vec3 | None:
    lower_left, lower_right, upper_left, _ = corners
    u = [lower_right[i] - lower_left[i] for i in range(3)]
    v = [upper_left[i] - lower_left[i] for i in range(3)]
    cross = (
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    )
    length = math.sqrt(cross[0] ** 2 + cross[1] ** 2 + cross[2] ** 2)
    if not length > 0.0:
        return None
    return (cross[0] / length, cross[1] / length, cross[2] / length)


def _split(payload: bytes) -> tuple[dict[str, Any], memoryview]:
    """The JSON of a GLB and a view of its binary chunk."""
    if len(payload) < 20 or payload[:4] != b"glTF":
        raise ValueError("not a GLB")
    version, total = struct.unpack_from("<II", payload, 4)
    if version != 2 or total != len(payload):
        raise ValueError("unsupported GLB header")
    json_length, json_kind = struct.unpack_from("<I4s", payload, 12)
    if json_kind != b"JSON" or 20 + json_length > len(payload):
        raise ValueError("the first GLB chunk is not JSON")
    document = json.loads(payload[20 : 20 + json_length])
    if not isinstance(document, dict):
        raise ValueError("the GLB JSON is not an object")
    at = 20 + json_length
    if at == len(payload):
        return document, memoryview(b"")
    if at + 8 > len(payload):
        raise ValueError("unsupported GLB binary chunk")
    binary_length, binary_kind = struct.unpack_from("<I4s", payload, at)
    if binary_kind != b"BIN\x00" or at + 8 + binary_length != len(payload):
        raise ValueError("unsupported GLB binary chunk")
    return document, memoryview(payload)[at + 8 :]


def _node_at(document: dict[str, Any], path: tuple[str, ...]) -> int | None:
    """The node that the occurrence IDs of ``path`` lead to from the scene root."""
    nodes = document.get("nodes")
    scenes = document.get("scenes")
    if not isinstance(nodes, list) or not isinstance(scenes, list) or not scenes:
        return None
    index = document.get("scene", 0)
    if not isinstance(index, int) or not 0 <= index < len(scenes):
        return None
    roots = scenes[index].get("nodes")
    if not isinstance(roots, list) or not roots or not isinstance(roots[0], int):
        return None
    current = roots[0]
    for ident in path:
        if not 0 <= current < len(nodes):
            return None
        following = None
        for child in nodes[current].get("children") or []:
            if not isinstance(child, int) or not 0 <= child < len(nodes):
                continue
            extras = nodes[child].get("extras")
            # A body node carries the ID of its body, not of an occurrence.
            if (
                isinstance(extras, dict)
                and extras.get("id") == ident
                and "body" not in extras
            ):
                following = child
                break
        if following is None:
            return None
        current = following
    return current if 0 <= current < len(nodes) else None


def add_pictures(payload: bytes, pictures: Sequence[Picture]) -> tuple[bytes, int]:
    """Append the pictures to a GLB; returns the new GLB and how many were placed.

    Nothing of what the GLB holds is changed. A picture whose node is not in
    the GLB, or whose corners span no area, is left out; ``payload`` itself is
    returned when no picture is placed.
    """
    if not pictures:
        return payload, 0
    document, binary = _split(payload)
    base = len(binary) + (-len(binary) % 4)
    added = bytearray()
    nodes = document.setdefault("nodes", [])
    views = document.setdefault("bufferViews", [])
    accessors = document.setdefault("accessors", [])
    materials = document.setdefault("materials", [])
    meshes = document.setdefault("meshes", [])
    images = document.setdefault("images", [])
    textures = document.setdefault("textures", [])
    samplers = document.setdefault("samplers", [])

    def view(data: bytes, target: int | None = None) -> int:
        added.extend(b"\x00" * (-len(added) % 4))
        entry: dict[str, Any] = {
            "buffer": 0,
            "byteOffset": base + len(added),
            "byteLength": len(data),
        }
        if target is not None:
            entry["target"] = target
        added.extend(data)
        views.append(entry)
        return len(views) - 1

    def accessor(buffer_view: int, kind: str, count: int, **more: Any) -> int:
        accessors.append(
            {
                "bufferView": buffer_view,
                "componentType": _FLOAT,
                "count": count,
                "type": kind,
                **more,
            }
        )
        return len(accessors) - 1

    shared: dict[str, int] = {}

    def common() -> dict[str, int]:
        """What every picture uses, written with the first one."""
        if not shared:
            # Linear filtering with mipmaps, and no repetition at the edges.
            samplers.append(
                {"magFilter": 9729, "minFilter": 9987, "wrapS": 33071, "wrapT": 33071}
            )
            shared["sampler"] = len(samplers) - 1
            # Two triangles: lower left, lower right, upper right, upper left,
            # counterclockwise from the side the image reads from.
            accessors.append(
                {
                    "bufferView": view(
                        struct.pack("<6H", 0, 1, 3, 0, 3, 2), _ELEMENT_ARRAY_BUFFER
                    ),
                    "componentType": _UNSIGNED_SHORT,
                    "count": 6,
                    "type": "SCALAR",
                }
            )
            shared["indices"] = len(accessors) - 1
            # glTF puts the origin of an image at its upper left.
            shared["texcoords"] = accessor(
                view(struct.pack("<8f", 0, 1, 1, 1, 0, 0, 1, 0), _ARRAY_BUFFER),
                "VEC2",
                4,
            )
        return shared

    texture_of: dict[int, int] = {}
    placed = 0
    for picture in pictures:
        parent = _node_at(document, picture.path)
        normal = _normal(picture.corners)
        if parent is None or normal is None:
            continue
        common()
        texture = texture_of.get(id(picture.image))
        if texture is None:
            images.append(
                {
                    "bufferView": view(picture.image),
                    "mimeType": picture.info.media_type,
                    "name": picture.name,
                }
            )
            textures.append({"sampler": shared["sampler"], "source": len(images) - 1})
            texture = len(textures) - 1
            texture_of[id(picture.image)] = texture
        opacity = min(max(float(picture.opacity), 0.0), 1.0)
        material: dict[str, Any] = {
            "name": f"picture {picture.name}",
            "pbrMetallicRoughness": {
                "baseColorTexture": {"index": texture},
                "baseColorFactor": [1.0, 1.0, 1.0, opacity],
                "metallicFactor": 0.0,
                "roughnessFactor": 1.0,
            },
            "doubleSided": True,
            "extensions": {_UNLIT: {}},
        }
        if opacity < 1.0:
            material["alphaMode"] = "BLEND"
        elif picture.info.alpha:
            material["alphaMode"] = "MASK"
            material["alphaCutoff"] = 0.5
        materials.append(material)
        flat = [
            corner[i] + LIFT_MM * normal[i]
            for corner in picture.corners
            for i in range(3)
        ]
        data = struct.pack("<12f", *flat)
        stored = struct.unpack("<12f", data)
        positions = accessor(
            view(data, _ARRAY_BUFFER),
            "VEC3",
            4,
            min=[min(stored[i::3]) for i in range(3)],
            max=[max(stored[i::3]) for i in range(3)],
        )
        normals = accessor(
            view(struct.pack("<12f", *(normal * 4)), _ARRAY_BUFFER), "VEC3", 4
        )
        meshes.append(
            {
                "name": f"picture {picture.name}",
                "primitives": [
                    {
                        "attributes": {
                            "POSITION": positions,
                            "NORMAL": normals,
                            "TEXCOORD_0": shared["texcoords"],
                        },
                        "indices": shared["indices"],
                        "material": len(materials) - 1,
                        "mode": 4,
                    }
                ],
            }
        )
        nodes.append(
            {
                "name": picture.name,
                "mesh": len(meshes) - 1,
                "extras": {"picture": True},
            }
        )
        nodes[parent].setdefault("children", []).append(len(nodes) - 1)
        placed += 1
    if not placed:
        return payload, 0
    used = document.setdefault("extensionsUsed", [])
    if _UNLIT not in used:
        used.append(_UNLIT)
    added.extend(b"\x00" * (-len(added) % 4))
    buffers = document.setdefault("buffers", [])
    if not buffers:
        buffers.append({})
    buffers[0]["byteLength"] = base + len(added)
    text = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    total = 12 + 8 + len(text) + 8 + base + len(added)
    return (
        b"".join(
            (
                struct.pack("<4sII", b"glTF", 2, total),
                struct.pack("<I4s", len(text), b"JSON"),
                text,
                struct.pack("<I4s", base + len(added), b"BIN\x00"),
                binary,
                b"\x00" * (base - len(binary)),
                added,
            )
        ),
        placed,
    )


__all__ = [
    "LIFT_MM",
    "MAX_IMAGE_BYTES",
    "MAX_IMAGE_PIXELS",
    "MAX_IMAGE_SIDE",
    "ImageInfo",
    "Picture",
    "add_pictures",
    "image_info",
    "image_problem",
    "package_pictures",
    "show_pictures",
]
