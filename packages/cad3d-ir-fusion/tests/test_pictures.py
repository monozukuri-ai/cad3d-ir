"""Canvases: the package lists them and the display GLB shows them."""

from __future__ import annotations

import json
import struct
import zlib
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from cad3d_ir.mesh import validate_glb_bytes

from cad3d_ir_fusion import FusionImporter, pictures
from cad3d_ir_fusion.pictures import (
    LIFT_MM,
    ImageInfo,
    Picture,
    add_pictures,
    image_info,
    image_problem,
    package_pictures,
    show_pictures,
)

from .conftest import DATA, needs_kit

OPTIONS = ImportOptions(
    include_visualization_mesh=True, include_brep=False, strict=False
)


def _reads_canvases() -> bool:
    if find_spec("buildf3d") is None:
        return False
    import buildf3d

    return hasattr(buildf3d, "CanvasInfo")


needs_canvases = pytest.mark.skipif(
    not _reads_canvases(), reason="the installed buildf3d does not read canvases"
)


def _png(rows: list[list[tuple[int, ...]]], *, palette: bool = False) -> bytes:
    """A PNG of RGB or RGBA pixels; with ``palette`` an indexed one with tRNS."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)

    width, height = len(rows[0]), len(rows)
    if palette:
        header = struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0)
        raw = b"".join(b"\x00" + bytes(width) for _ in rows)
        body = chunk(b"PLTE", bytes(3)) + chunk(b"tRNS", b"\x00")
    else:
        kind = 6 if len(rows[0][0]) == 4 else 2
        header = struct.pack(">IIBBBBB", width, height, 8, kind, 0, 0, 0)
        raw = b"".join(
            b"\x00" + bytes(v for pixel in row for v in pixel) for row in rows
        )
        body = b""
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + body
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _jpeg(width: int, height: int, *, frame: int = 0xC0) -> bytes:
    """The start of a JPEG: an application segment, a table and the frame header."""
    application = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + bytes(9)
    table = b"\xff\xc4" + struct.pack(">H", 4) + bytes(2)
    start = struct.pack(">HBHHB", 11, 8, height, width, 1) + bytes(3)
    return b"\xff\xd8" + application + table + bytes([0xFF, frame]) + start


RGBA = _png([[(255, 0, 0, 255), (0, 0, 0, 0)]])
RGB = _png([[(255, 0, 0)], [(0, 255, 0)], [(0, 0, 255)]])


def _glb(document: dict[str, Any], binary: bytes = b"") -> bytes:
    text = json.dumps(document, separators=(",", ":")).encode()
    text += b" " * (-len(text) % 4)
    chunks = struct.pack("<I4s", len(text), b"JSON") + text
    if binary:
        chunks += struct.pack("<I4s", len(binary), b"BIN\x00") + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks


def _parts(payload: bytes) -> tuple[dict[str, Any], bytes]:
    magic, version, total = struct.unpack_from("<4sII", payload, 0)
    assert (magic, version, total) == (b"glTF", 2, len(payload))
    length, kind = struct.unpack_from("<I4s", payload, 12)
    assert kind == b"JSON"
    document = json.loads(payload[20 : 20 + length])
    at = 20 + length
    if at == len(payload):
        return document, b""
    binary_length, kind = struct.unpack_from("<I4s", payload, at)
    assert kind == b"BIN\x00" and at + 8 + binary_length == len(payload)
    assert binary_length % 4 == 0
    return document, payload[at + 8 :]


def _values(document: dict[str, Any], binary: bytes, accessor: int) -> list[Any]:
    item = document["accessors"][accessor]
    view = document["bufferViews"][item["bufferView"]]
    width = {"SCALAR": 1, "VEC2": 2, "VEC3": 3}[item["type"]]
    code = {5126: "f", 5123: "H"}[item["componentType"]]
    flat = struct.unpack_from(
        f"<{item['count'] * width}{code}", binary, view["byteOffset"]
    )
    if width == 1:
        return list(flat)
    return [flat[i : i + width] for i in range(0, len(flat), width)]


def _image(document: dict[str, Any], binary: bytes, image: int) -> bytes:
    view = document["bufferViews"][document["images"][image]["bufferView"]]
    return binary[view["byteOffset"] : view["byteOffset"] + view["byteLength"]]


def _flat(corners: list[list[float]]) -> list[float]:
    return [value for corner in corners for value in corner]


def _pictures(document: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    return [
        (index, node)
        for index, node in enumerate(document["nodes"])
        if (node.get("extras") or {}).get("picture") is True
    ]


def _parent(document: dict[str, Any], child: int) -> dict[str, Any]:
    (found,) = [n for n in document["nodes"] if child in n.get("children", [])]
    return found


def _tree() -> bytes:
    """A GLB with a triangle under two occurrences that hold the same child."""
    binary = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    return _glb(
        {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [
                {"name": "root", "children": [1, 2]},
                {"name": "a1", "extras": {"id": "a1"}, "children": [3, 5]},
                {"name": "a2", "extras": {"id": "a2"}, "children": [4]},
                {"name": "x under a1", "extras": {"id": "x"}},
                {"name": "x under a2", "extras": {"id": "x"}},
                # A body of a1 that happens to carry the ID of the child.
                {"name": "body", "mesh": 0, "extras": {"id": "x", "body": "x"}},
            ],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "mode": 4}]}],
            "materials": [{"name": "faces"}],
            "accessors": [
                {
                    "bufferView": 0,
                    "componentType": 5126,
                    "count": 3,
                    "type": "VEC3",
                    "min": [0, 0, 0],
                    "max": [1, 1, 0],
                }
            ],
            "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": 36}],
            "buffers": [{"byteLength": 36}],
        },
        binary,
    )


def _picture(path: tuple[str, ...] = (), **values: Any) -> Picture:
    image = values.pop("image", RGBA)
    values.setdefault("corners", ((0, 0, 0), (4, 0, 0), (0, 2, 0), (4, 2, 0)))
    return Picture(name="art", path=path, image=image, info=image_info(image), **values)


# -- images ---------------------------------------------------------------------------


def test_image_info_reads_the_kind_the_size_and_the_transparency() -> None:
    assert image_info(RGBA) == ImageInfo("image/png", 2, 1, True)
    assert image_info(RGB) == ImageInfo("image/png", 1, 3, False)
    # An indexed image is transparent through its tRNS chunk.
    indexed = _png([[(0,)] * 5] * 2, palette=True)
    assert image_info(indexed) == ImageInfo("image/png", 5, 2, True)
    assert image_info(_jpeg(640, 480)) == ImageInfo("image/jpeg", 640, 480, False)
    # A progressive frame; the table before it is not taken for one.
    assert image_info(_jpeg(3, 7, frame=0xC2)) == ImageInfo("image/jpeg", 3, 7, False)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"GIF89a" + bytes(20),
        RGBA[:20],
        b"\xff\xd8\x00\x00\x00\x00",
        _jpeg(1, 1)[:-9],
    ],
)
def test_image_info_knows_nothing_else(data: bytes) -> None:
    assert image_info(data) is None


def test_images_that_a_browser_should_not_decode_are_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert image_problem(RGBA, image_info(RGBA)) is None
    assert image_problem(b"text", None) == "the image is neither PNG nor JPEG"
    assert "no size" in image_problem(RGBA, ImageInfo("image/png", 0, 4, False))
    wide = ImageInfo("image/png", pictures.MAX_IMAGE_SIDE + 1, 1, False)
    assert "pixels" in image_problem(RGBA, wide)
    large = ImageInfo("image/png", 8000, 8000, False)
    assert image_problem(RGBA, large) == "the image is 8000 x 8000 pixels"
    monkeypatch.setattr(pictures, "MAX_IMAGE_BYTES", len(RGBA) - 1)
    assert "larger than" in image_problem(RGBA, image_info(RGBA))


# -- the display GLB --------------------------------------------------------------


def test_a_picture_is_a_textured_rectangle_in_front_of_its_plane() -> None:
    before = _tree()
    after, placed = add_pictures(before, [_picture()])
    assert placed == 1
    old, old_binary = _parts(before)
    new, binary = _parts(after)
    # Nothing of the GLB changes: the new parts come after the old ones.
    assert binary[: len(old_binary)] == old_binary
    assert new["buffers"] == [{"byteLength": len(binary)}]
    for key in ("meshes", "materials", "accessors", "bufferViews"):
        assert new[key][: len(old[key])] == old[key]
    assert new["nodes"][1:6] == old["nodes"][1:]
    ((index, node),) = _pictures(new)
    assert new["nodes"][0] == {"name": "root", "children": [1, 2, index]}
    assert node == {"name": "art", "mesh": 1, "extras": {"picture": True}}

    (primitive,) = new["meshes"][1]["primitives"]
    assert primitive["mode"] == 4
    positions = _values(new, binary, primitive["attributes"]["POSITION"])
    lift = struct.unpack("<f", struct.pack("<f", LIFT_MM))[0]
    assert positions == [(0, 0, lift), (4, 0, lift), (0, 2, lift), (4, 2, lift)]
    accessor = new["accessors"][primitive["attributes"]["POSITION"]]
    assert (accessor["min"], accessor["max"]) == ([0, 0, lift], [4, 2, lift])
    assert _values(new, binary, primitive["attributes"]["NORMAL"]) == [(0, 0, 1)] * 4
    # The image keeps its left edge at the first and third corner, and glTF
    # counts its rows from the top.
    assert _values(new, binary, primitive["attributes"]["TEXCOORD_0"]) == [
        (0, 1),
        (1, 1),
        (0, 0),
        (1, 0),
    ]
    # Counterclockwise from the side the normal points to.
    assert _values(new, binary, primitive["indices"]) == [0, 1, 3, 0, 3, 2]

    material = new["materials"][primitive["material"]]
    assert material["extensions"] == {"KHR_materials_unlit": {}}
    assert material["doubleSided"] is True
    assert (material["alphaMode"], material["alphaCutoff"]) == ("MASK", 0.5)
    colour = material["pbrMetallicRoughness"]
    assert colour["baseColorFactor"] == [1.0, 1.0, 1.0, 1.0]
    texture = new["textures"][colour["baseColorTexture"]["index"]]
    assert new["samplers"][texture["sampler"]]["wrapS"] == 33071
    assert new["images"][texture["source"]]["mimeType"] == "image/png"
    assert _image(new, binary, texture["source"]) == RGBA
    assert new["extensionsUsed"] == ["KHR_materials_unlit"]
    for view in new["bufferViews"]:
        assert view["byteOffset"] % 4 == 0
        assert view["byteOffset"] + view["byteLength"] <= len(binary)


def test_transparency_follows_the_image_and_the_opacity() -> None:
    shown = [
        _picture(image=RGB),
        _picture(opacity=0.25),
        _picture(image=RGB, opacity=7),
    ]
    document, _ = _parts(add_pictures(_tree(), shown)[0])
    opaque, faint, clamped = document["materials"][1:]
    assert "alphaMode" not in opaque and "alphaCutoff" not in opaque
    assert faint["alphaMode"] == "BLEND" and "alphaCutoff" not in faint
    assert faint["pbrMetallicRoughness"]["baseColorFactor"][3] == 0.25
    assert clamped["pbrMetallicRoughness"]["baseColorFactor"][3] == 1.0
    # Two pictures of one image share its texture.
    assert len(document["images"]) == 2
    assert [
        m["pbrMetallicRoughness"]["baseColorTexture"]["index"]
        for m in document["materials"][1:]
    ] == [0, 1, 0]
    assert len(document["samplers"]) == 1


def test_a_picture_hangs_under_the_occurrence_its_path_leads_to() -> None:
    shown = [_picture(("a1", "x")), _picture(("a2", "x")), _picture(("a2",))]
    document, _ = _parts(add_pictures(_tree(), shown)[0])
    names = [_parent(document, index)["name"] for index, _ in _pictures(document)]
    # The body of a1 carries the ID "x" too; it is not an occurrence.
    assert names == ["x under a1", "x under a2", "a2"]


def test_the_lift_follows_the_normal_of_the_rectangle() -> None:
    # The first axis reversed, as on the under side of a board: the normal
    # points down and the picture is drawn below its plane.
    under = _picture(corners=((4, 0, 0), (0, 0, 0), (4, 2, 0), (0, 2, 0)))
    document, binary = _parts(add_pictures(_tree(), [under])[0])
    (primitive,) = document["meshes"][1]["primitives"]
    assert (
        _values(document, binary, primitive["attributes"]["NORMAL"]) == [(0, 0, -1)] * 4
    )
    heights = {
        p[2] for p in _values(document, binary, primitive["attributes"]["POSITION"])
    }
    assert heights == {-struct.unpack("<f", struct.pack("<f", LIFT_MM))[0]}


def test_pictures_without_a_node_or_an_area_are_left_out() -> None:
    before = _tree()
    line = ((0, 0, 0), (4, 0, 0), (8, 0, 0), (12, 0, 0))
    lost = [_picture(("a3",)), _picture(("a1", "a2")), _picture(corners=line)]
    after, placed = add_pictures(before, lost)
    assert (after is before, placed) == (True, 0)
    assert add_pictures(before, []) == (before, 0)
    after, placed = add_pictures(before, [*lost, _picture(("a1",))])
    assert placed == 1
    assert len(_pictures(_parts(after)[0])) == 1


def test_a_glb_without_a_binary_chunk_takes_pictures() -> None:
    bare = _glb(
        {
            "asset": {"version": "2.0"},
            "scenes": [{"nodes": [0]}],
            "nodes": [{"name": "root"}],
        }
    )
    document, binary = _parts(add_pictures(bare, [_picture()])[0])
    assert document["buffers"] == [{"byteLength": len(binary)}]
    assert _image(document, binary, 0) == RGBA
    assert document["nodes"][0]["children"] == [1]


@pytest.mark.parametrize("payload", [b"", b"glTF" + bytes(16), _tree()[:-4]])
def test_what_is_not_a_glb_is_refused(payload: bytes) -> None:
    with pytest.raises(ValueError):
        add_pictures(payload, [_picture()])


def test_only_entries_of_the_documented_form_are_pictures() -> None:
    corners = [[0, 0, 0], [4, 0, 0], [0, 2, 0], [4, 2, 0]]
    good = {
        "name": "Top",
        "resource_id": "r1",
        "occurrence_path": ["a1"],
        "corners": corners,
    }
    listed = [
        good,
        {**good, "name": "", "opacity": 0.5, "occurrence_path": []},
        "text",
        {**good, "resource_id": 7},
        {**good, "occurrence_path": "a1"},
        {**good, "occurrence_path": [1]},
        {**good, "corners": corners[:3]},
        {**good, "corners": [[0, 0, float("nan")], *corners[1:]]},
        {**good, "corners": [[0, 0, True], *corners[1:]]},
        {**good, "opacity": "1"},
        {**good, "resource_id": "missing"},
        {**good, "resource_id": "text"},
    ]
    asked: list[str] = []

    def read(resource_id: str) -> bytes | None:
        asked.append(resource_id)
        return {"r1": RGBA, "text": b"not an image"}.get(resource_id)

    class Package:
        metadata = {"pictures": listed}

    first, second = package_pictures(Package(), read)
    assert (first.name, first.path, first.opacity) == ("Top", ("a1",), 1.0)
    assert first.corners == (
        (0.0, 0.0, 0.0),
        (4.0, 0.0, 0.0),
        (0.0, 2.0, 0.0),
        (4.0, 2.0, 0.0),
    )
    assert (second.name, second.path, second.opacity) == ("picture", (), 0.5)
    assert first.info == ImageInfo("image/png", 2, 1, True)
    # One read for each resource, and one image object for its pictures.
    assert asked == ["r1", "missing", "text"]
    assert first.image is second.image

    class Empty:
        metadata = {"pictures": {"name": "Top"}}

    assert package_pictures(Empty(), read) == []
    assert package_pictures(object(), read) == []


# -- the importer ------------------------------------------------------------------


def _import(
    path: Path, tmp_path: Path, options: ImportOptions = OPTIONS
) -> tuple[Any, Any]:
    root = tmp_path / "package"
    result = FusionImporter().import_file(
        path, options=options, resources=DirectoryResourceWriter(root)
    )
    validate_package(result.package, resource_root=root)
    by_id = {item.id: item for item in result.package.resources}

    def read(resource_id: str) -> bytes | None:
        record = by_id.get(resource_id)
        return None if record is None else (root / record.uri).read_bytes()

    return result, read


def _images_of(path: Path, member: str = "") -> dict[str, bytes]:
    """The image files of a fixture archive, by the end of their member name."""
    import zipfile

    archive = zipfile.ZipFile(path)
    if member:
        import io

        archive = zipfile.ZipFile(io.BytesIO(archive.read(member)))
    return {
        name.rsplit("/", 1)[-1]: archive.read(name)
        for name in archive.namelist()
        if "/Images.BlobParts/" in name
    }


@needs_kit
@needs_canvases
def test_board_lists_its_canvases_and_keeps_the_mesh_free_of_them(
    tmp_path: Path,
) -> None:
    result, read = _import(DATA / "board.f3d", tmp_path)
    package = result.package
    occurrence = {item.name: item.id for item in package.occurrences}
    listed = package.metadata["pictures"]
    assert [(item["name"], item["occurrence_path"]) for item in listed] == [
        ("Board Top", []),
        ("Board Bottom", []),
        # The peg that a path record hides shows no label.
        ("Label", [occurrence["Peg:1"]]),
        ("Label", [occurrence["Peg:3"]]),
    ]
    top, bottom, label, other = listed
    # Lower left, lower right, upper left, upper right, in millimetres. The
    # top lies on the face of the plate; the bottom reads from below.
    assert _flat(top["corners"]) == pytest.approx(
        _flat([[0, 0, 2], [40, 0, 2], [0, 30, 2], [40, 30, 2]])
    )
    assert _flat(bottom["corners"]) == pytest.approx(
        _flat([[40, 0, -0.01], [0, 0, -0.01], [40, 30, -0.01], [0, 30, -0.01]])
    )
    assert _flat(label["corners"]) == pytest.approx(
        _flat([[-2, -2, 10], [2, -2, 10], [-2, 2, 10], [2, 2, 10]])
    )
    assert [item["opacity"] for item in listed] == [1.0, 1.0, 0.5, 0.5]
    assert label["resource_id"] == other["resource_id"]

    files = _images_of(DATA / "board.f3d")
    images = [
        item
        for item in package.resources
        if item.properties.get("role") == "picture-image"
    ]
    assert [read(item.id) for item in images] == [
        files["Image.top.png"],
        files["Image.bottom.png"],
        files["Image.label.png"],
    ]
    assert [item.id for item in images] == [
        top["resource_id"],
        bottom["resource_id"],
        label["resource_id"],
    ]
    assert [
        (i.media_type, i.properties["width"], i.properties["height"]) for i in images
    ] == [
        ("image/png", 4, 2),
        ("image/png", 2, 2),
        ("image/png", 2, 2),
    ]
    assert [item.properties["alpha"] for item in images] == [True, False, True]
    assert {item.source.source_kind for item in images} == {"fusion-canvas"}

    # The visualization holds the bodies only, as without canvases.
    plain = read(package.visualizations[0].resource_id)
    assert validate_glb_bytes(plain).valid
    document, _ = _parts(plain)
    assert "images" not in document and "textures" not in document
    assert _pictures(document) == []

    details = {item.code: item for item in result.diagnostics}
    shown = details["FUSION_CANVASES_SHOWN"]
    assert (shown.severity, shown.action) == ("info", "preserved")
    assert shown.details == {"canvases": 4, "pictures": 4}
    skipped = details["FUSION_CANVAS_SKIPPED"]
    assert (skipped.severity, skipped.action) == ("warning", "skipped")
    assert skipped.details == {
        "canvases": 1,
        "reasons": {"the design does not hold the image file": 1},
    }
    assert "1 canvas image of the design could not be shown" in skipped.message
    counts = {
        key: result.statistics[key]
        for key in ("canvases", "canvases_skipped", "pictures")
    }
    assert counts == {"canvases": 4, "canvases_skipped": 1, "pictures": 4}


@needs_kit
@needs_canvases
def test_board_is_shown_with_its_pictures(tmp_path: Path) -> None:
    result, read = _import(DATA / "board.f3d", tmp_path)
    package = result.package
    plain = read(package.visualizations[0].resource_id)
    shown, count = show_pictures(plain, package, read)
    assert count == 4
    document, binary = _parts(shown)
    old, old_binary = _parts(plain)
    assert binary[: len(old_binary)] == old_binary
    # The nodes of the bodies stay; a node only gains its pictures as children.
    for was, now in zip(old["nodes"], document["nodes"], strict=False):
        kept = len(was.get("children", []))
        assert {**now, "children": now.get("children", [])[:kept]} == {
            **was,
            "children": was.get("children", []),
        }

    found = _pictures(document)
    assert [index for index, _ in found] == list(
        range(len(old["nodes"]), len(document["nodes"]))
    )
    assert [node["name"] for _, node in found] == [
        "Board Top",
        "Board Bottom",
        "Label",
        "Label",
    ]
    above = [_parent(document, index) for index, _ in found]
    assert [node["name"] for node in above] == ["Board", "Board", "Peg:1", "Peg:3"]
    assert above[0] is document["nodes"][document["scenes"][0]["nodes"][0]]

    def heights(node: dict[str, Any]) -> set[float]:
        (primitive,) = document["meshes"][node["mesh"]]["primitives"]
        points = _values(document, binary, primitive["attributes"]["POSITION"])
        return {round(point[2], 5) for point in points}

    # In front of the plane: above the top of the plate, below its under side.
    assert [heights(node) for _, node in found] == [{2.01}, {-0.02}, {10.01}, {10.01}]
    materials = [
        document["materials"][
            document["meshes"][node["mesh"]]["primitives"][0]["material"]
        ]
        for _, node in found
    ]
    assert [item.get("alphaMode") for item in materials] == [
        "MASK",
        None,
        "BLEND",
        "BLEND",
    ]
    files = _images_of(DATA / "board.f3d")
    assert [
        _image(document, binary, index) for index in range(len(document["images"]))
    ] == [
        files["Image.top.png"],
        files["Image.bottom.png"],
        files["Image.label.png"],
    ]


@needs_kit
@needs_canvases
def test_pictures_of_a_linked_design_follow_its_occurrence(tmp_path: Path) -> None:
    result, read = _import(DATA / "rack.f3z", tmp_path)
    package = result.package
    listed = package.metadata["pictures"]
    names = {item.id: item.name for item in package.occurrences}
    # The rack itself has no canvases; the board it links to has them.
    paths = [
        (item["name"], [names[step] for step in item["occurrence_path"]])
        for item in listed
    ]
    link = paths[0][1][0]
    assert paths == [
        ("Board Top", [link]),
        ("Board Bottom", [link]),
        ("Label", [link, "Peg:1"]),
        ("Label", [link, "Peg:3"]),
    ]
    files = _images_of(DATA / "rack.f3z", "part.f3d")
    assert read(listed[0]["resource_id"]) == files["Image.top.png"]
    shown, count = show_pictures(
        read(package.visualizations[0].resource_id), package, read
    )
    assert count == 4
    document, _ = _parts(shown)
    above = [_parent(document, index) for index, _ in _pictures(document)]
    # The pegs of the rack have the same names; the labels hang under the
    # pegs of the linked board.
    link_node = above[0]
    assert above[1] is link_node
    assert [node["name"] for node in above[2:]] == ["Peg:1", "Peg:3"]
    children = [document["nodes"][child] for child in link_node["children"]]
    assert above[2] in children and above[3] in children


@needs_kit
def test_a_design_without_canvases_lists_none(tmp_path: Path) -> None:
    result, read = _import(DATA / "tray.f3d", tmp_path)
    package = result.package
    assert "pictures" not in package.metadata
    assert not [item for item in result.diagnostics if "CANVAS" in item.code]
    plain = read(package.visualizations[0].resource_id)
    shown, count = show_pictures(plain, package, read)
    assert (shown is plain, count) == (True, 0)


@needs_kit
@needs_canvases
def test_without_the_visualization_no_picture_is_written(tmp_path: Path) -> None:
    options = ImportOptions(
        include_visualization_mesh=False, include_brep=True, strict=False
    )
    result, _ = _import(DATA / "board.f3d", tmp_path, options)
    package = result.package
    assert "pictures" not in package.metadata
    assert not [
        item
        for item in package.resources
        if item.properties.get("role") == "picture-image"
    ]
    assert "FUSION_CANVASES_SHOWN" not in {item.code for item in result.diagnostics}
    assert result.statistics["pictures"] == 0
