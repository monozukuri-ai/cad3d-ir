from __future__ import annotations

import json
import shutil
import struct
from importlib.util import find_spec
from pathlib import Path

import pytest

DATA = Path(__file__).parent / "data"

needs_kit = pytest.mark.skipif(
    find_spec("cq_acis") is None,
    reason="cq-acis is not installed (it needs Python 3.11 or later)",
)


def _copy(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    shutil.copyfile(DATA / name, path)
    return path


@pytest.fixture
def plate_path(tmp_path: Path) -> Path:
    """A named, coloured plate with a red top face and a post moved onto it."""
    return _copy(tmp_path, "plate.sat")


@pytest.fixture
def sheets_path(tmp_path: Path) -> Path:
    """A double-sided square, a box without its top and a body without faces."""
    return _copy(tmp_path, "sheets.sat")


@pytest.fixture
def metres_path(tmp_path: Path) -> Path:
    """A box of a model in metres, named under a key."""
    return _copy(tmp_path, "metres.sat")


@pytest.fixture
def unitless_path(tmp_path: Path) -> Path:
    """A box in an unverified save format with no unit in the header."""
    return _copy(tmp_path, "unitless.sat")


@pytest.fixture
def broken_path(tmp_path: Path) -> Path:
    """A box with one face on an unknown surface type."""
    return _copy(tmp_path, "broken.sat")


@pytest.fixture
def touching_path(tmp_path: Path) -> Path:
    """Two cubes in one shell that share one edge."""
    return _copy(tmp_path, "touching.sat")


@pytest.fixture
def wire_path(tmp_path: Path) -> Path:
    """A model whose only body holds no face."""
    return _copy(tmp_path, "wire.sat")


@pytest.fixture
def block_path(tmp_path: Path) -> Path:
    """A box as ShapeManager binary, 10 mm per unit."""
    return _copy(tmp_path, "block.smb")


def glb_json(payload: bytes) -> dict:
    """The JSON chunk of a glTF binary."""
    length = struct.unpack_from("<I", payload, 12)[0]
    return json.loads(payload[20 : 20 + length].decode("utf-8"))


def step_colours(path: Path) -> list[tuple[str, str | None, list[str]]]:
    """Per component of a STEP assembly: the kind of its shape, the colour of
    the shape and the colours given to its faces, read back through XDE."""
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopAbs import TopAbs_FACE
    from OCP.XCAFApp import XCAFApp_Application
    from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

    document = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    XCAFApp_Application.GetApplication_s().NewDocument(
        TCollection_ExtendedString("MDTV-XCAF"), document
    )
    reader = STEPCAFControl_Reader()
    reader.SetColorMode(True)
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    reader.Transfer(document)
    shapes = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    colours = XCAFDoc_DocumentTool.ColorTool_s(document.Main())

    def colour(label) -> str | None:
        for kind in (XCAFDoc_ColorSurf, XCAFDoc_ColorGen):
            found = Quantity_Color()
            if colours.GetColor_s(label, kind, found):
                values = found.Values(Quantity_TOC_sRGB)
                return "#{:02x}{:02x}{:02x}".format(*(round(v * 255) for v in values))
        return None

    free = TDF_LabelSequence()
    shapes.GetFreeShapes(free)
    components = TDF_LabelSequence()
    shapes.GetComponents_s(free.Value(1), components, False)
    out = []
    for position in range(1, components.Length() + 1):
        referred = TDF_Label()
        assert shapes.GetReferredShape_s(components.Value(position), referred)
        parts = TDF_LabelSequence()
        shapes.GetSubShapes_s(referred, parts)
        faces = sorted(
            colour(parts.Value(index)) or "-"
            for index in range(1, parts.Length() + 1)
            if shapes.GetShape_s(parts.Value(index)).ShapeType() == TopAbs_FACE
        )
        kind = str(shapes.GetShape_s(referred).ShapeType()).rsplit("_", 1)[-1]
        out.append((kind, colour(referred), faces))
    return out
