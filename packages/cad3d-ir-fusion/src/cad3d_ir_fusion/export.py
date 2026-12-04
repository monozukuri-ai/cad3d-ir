"""Write a Fusion design as STEP from its converted exact bodies.

The solids are the current bodies of the design as cq-acis converts them,
placed where the shown occurrences put them. The STEP file is a flat assembly:
one component per placed body, named after the body. Hidden occurrences and
hidden bodies are left out.

Bodies and faces carry the colour of their appearance; textures and
transparency are not read. Every colour is given to a solid or to a face of a
shape: placements of a body share one shape, and a placement that an
occurrence appearance colours differently is written as a shape of its own, so
no reader has to resolve a colour given to one instance of a shared shape.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cad3d_ir_step.export import (
    STEP_SCHEMAS,
    STEP_UNITS,
    StepSchema,
    StepUnit,
    _new_document,
    _rgba,
    _validate,
    _write_document,
    quiet_occt,
)
from cad3d_ir_step.shapes import location_from_matrix

from cad3d_ir_fusion.errors import FusionExportError
from cad3d_ir_fusion.importer import FusionSource, classify, placements, read_source

_DEFAULT_NAME = "model"


@dataclass(frozen=True, slots=True)
class FusionStepResult:
    """What :func:`export_step` wrote."""

    path: Path
    byte_length: int
    schema: StepSchema
    unit: StepUnit
    kind: str | None
    bodies: int
    placed: int
    approximated_bodies: int
    skipped: tuple[tuple[str, str], ...]
    coloured_placements: int = 0
    coloured_faces: int = 0


def _set_name(label: Any, name: str) -> None:
    """Name a label from a Python string (UTF-8, so non-ASCII names survive)."""
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name

    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))


def _paint(
    shape_tool: Any,
    color_tool: Any,
    label: Any,
    shape: Any,
    colour: Any,
    face_colours: dict[int, Any],
) -> int:
    """Colour the solids of a shape label and its faces with their own appearance.

    A body can hold several solids; the colour goes to each of them, because a
    colour on their compound does not reach the solids of the STEP file.
    Returns the number of faces coloured.
    """
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.XCAFDoc import XCAFDoc_ColorSurf

    if colour is not None:
        if shape.ShapeType() == TopAbs_SOLID:
            color_tool.SetColor(label, _rgba(colour), XCAFDoc_ColorSurf)
        else:
            explorer = TopExp_Explorer(shape, TopAbs_SOLID)
            while explorer.More():
                solid = shape_tool.AddSubShape(label, explorer.Current())
                if not solid.IsNull():
                    color_tool.SetColor(solid, _rgba(colour), XCAFDoc_ColorSurf)
                explorer.Next()
    painted = 0
    if face_colours:
        faces = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
        for index, face_colour in face_colours.items():
            if face_colour == colour or not 1 <= index <= faces.Extent():
                continue
            face = shape_tool.AddSubShape(label, faces.FindKey(index))
            if face.IsNull():
                continue
            color_tool.SetColor(face, _rgba(face_colour), XCAFDoc_ColorSurf)
            painted += 1
    return painted


def export_step(
    src: Path | str | FusionSource,
    dst: Path | str,
    *,
    schema: StepSchema = "AP214",
    unit: StepUnit = "mm",
    name: str | None = None,
    limits: Any | None = None,
) -> FusionStepResult:
    """Write the converted bodies of a design as a STEP assembly.

    ``src`` may be a path or a :class:`FusionSource` read with conversion. The
    destination must not exist. Bodies that did not convert are listed in
    ``skipped`` with their reason. ``coloured_faces`` counts the faces coloured
    on the written shapes.
    """
    _validate(schema, unit)
    target = Path(dst)
    if target.exists():
        raise FusionExportError(f"destination already exists: {target}")
    source = src if isinstance(src, FusionSource) else read_source(src, limits=limits)
    if source.read_error is not None:
        raise FusionExportError(
            f"buildf3d could not read {source.path}: {source.read_error.message}"
        )
    if source.kernel_missing:
        raise FusionExportError(
            f"the bodies of {source.path} were not converted to OCCT: "
            "the geometry kernel is not installed"
        )
    classification = classify(source)
    skipped = tuple(
        (body.label, body.reason or body.status)
        for body in classification.bodies
        if body.shape is None
    )
    placed = placements(source)
    if not placed:
        raise FusionExportError(
            f"no body of {source.path} yielded a shape to write as STEP"
        )

    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    document = _new_document()
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(document.Main())
    coloured_placements = 0
    coloured_faces = 0
    with quiet_occt():
        root = shape_tool.NewShape()
        _set_name(root, (name or source.path.stem or _DEFAULT_NAME).strip())
        labels: dict[tuple[int, Any], Any] = {}
        written: set[int] = set()
        counts: dict[str, int] = {}
        for item in placed:
            body = item.body
            label = labels.get((body.index, item.colour))
            if label is None:
                # The first colour of a body is written on its shape; another
                # colour gets a copy of the topology over the same geometry.
                shape = body.shape
                if body.index in written:
                    shape = BRepBuilderAPI_Copy(shape, False, False).Shape()
                written.add(body.index)
                label = shape_tool.AddShape(shape, False)
                labels[(body.index, item.colour)] = label
                _set_name(label, item.label)
                coloured_faces += _paint(
                    shape_tool, color_tool, label, shape, item.colour, body.face_colours
                )
            component = shape_tool.AddComponent(
                root, label, location_from_matrix(item.matrix)
            )
            counts[item.label] = counts.get(item.label, 0) + 1
            _set_name(component, f"{item.label}:{counts[item.label]}")
            if item.colour is not None:
                coloured_placements += 1
        shape_tool.UpdateAssemblies()
    byte_length = _write_document(
        document,
        target,
        schema=schema,
        unit=unit,
        tessellated=False,
        colors=bool(coloured_placements or coloured_faces),
    )
    converted = classification.converted
    return FusionStepResult(
        path=target,
        byte_length=byte_length,
        schema=schema,
        unit=unit,
        kind=source.kind,
        bodies=len(converted),
        placed=len(placed),
        approximated_bodies=sum(not body.exact for body in converted),
        skipped=skipped,
        coloured_placements=coloured_placements,
        coloured_faces=coloured_faces,
    )


__all__ = ["STEP_SCHEMAS", "STEP_UNITS", "FusionStepResult", "export_step"]
