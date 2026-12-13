"""Write a Fusion design as STEP from its converted exact bodies.

The shapes are the current bodies of the design as cq-acis converts them,
placed where the shown occurrences put them. The STEP file is a flat assembly:
one component per placed body, named after the body. Hidden occurrences and
hidden bodies are left out. A solid is written as a solid. A body shown by its
faces (a surface body, or a body that did not close into a solid) is written
as those faces, without a volume; ``surfaces=False`` leaves such bodies out.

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
    """What :func:`export_step` wrote.

    ``bodies`` counts the solids and ``surface_bodies`` the bodies written as
    faces; ``placed`` counts the places of both. ``skipped`` lists the bodies
    that are not in the file with their reason.
    """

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
    surface_bodies: int = 0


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
    solid: bool = True,
) -> int:
    """Colour the solids of a shape label and its faces with their own appearance.

    A body can hold several solids; the colour goes to each of them, because a
    colour on their compound does not reach the solids of the STEP file. A
    body without solids (``solid`` false) takes the colour on each of its
    faces. Returns the number of faces coloured with an appearance of their
    own.
    """
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.XCAFDoc import XCAFDoc_ColorSurf

    faces = TopTools_IndexedMapOfShape()
    if face_colours or not solid:
        TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    if colour is not None:
        if shape.ShapeType() == TopAbs_SOLID:
            color_tool.SetColor(label, _rgba(colour), XCAFDoc_ColorSurf)
        elif solid:
            explorer = TopExp_Explorer(shape, TopAbs_SOLID)
            while explorer.More():
                part = shape_tool.AddSubShape(label, explorer.Current())
                if not part.IsNull():
                    color_tool.SetColor(part, _rgba(colour), XCAFDoc_ColorSurf)
                explorer.Next()
        else:
            for index in range(1, faces.Extent() + 1):
                own = face_colours.get(index)
                if own is not None and own != colour:
                    continue
                face = shape_tool.AddSubShape(label, faces.FindKey(index))
                if not face.IsNull():
                    color_tool.SetColor(face, _rgba(colour), XCAFDoc_ColorSurf)
    painted = 0
    if face_colours:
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
    surfaces: bool = True,
    limits: Any | None = None,
) -> FusionStepResult:
    """Write the converted bodies of a design as a STEP assembly.

    ``src`` may be a path or a :class:`FusionSource` read with conversion. The
    destination must not exist. Bodies that are not written are listed in
    ``skipped`` with their reason: those without a shape and, with
    ``surfaces=False``, those shown by their faces. ``coloured_faces`` counts
    the faces coloured on the written shapes.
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
    written = [body for body in classification.converted if body.solid or surfaces]
    kept = {body.index for body in written}
    skipped = tuple(
        (body.label, body.reason or body.status)
        for body in classification.bodies
        if body.index not in kept
    )
    placed = [item for item in placements(source) if item.body.index in kept]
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
        shared: set[int] = set()
        counts: dict[str, int] = {}
        for item in placed:
            body = item.body
            label = labels.get((body.index, item.colour))
            if label is None:
                # The first colour of a body is written on its shape; another
                # colour gets a copy of the topology over the same geometry.
                shape = body.shape
                if body.index in shared:
                    shape = BRepBuilderAPI_Copy(shape, False, False).Shape()
                shared.add(body.index)
                label = shape_tool.AddShape(shape, False)
                labels[(body.index, item.colour)] = label
                _set_name(label, item.label)
                coloured_faces += _paint(
                    shape_tool,
                    color_tool,
                    label,
                    shape,
                    item.colour,
                    body.face_colours,
                    body.solid,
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
    return FusionStepResult(
        path=target,
        byte_length=byte_length,
        schema=schema,
        unit=unit,
        kind=source.kind,
        bodies=sum(body.solid for body in written),
        placed=len(placed),
        approximated_bodies=sum(not body.exact for body in written),
        skipped=skipped,
        coloured_placements=coloured_placements,
        coloured_faces=coloured_faces,
        surface_bodies=sum(not body.solid for body in written),
    )


__all__ = ["STEP_SCHEMAS", "STEP_UNITS", "FusionStepResult", "export_step"]
