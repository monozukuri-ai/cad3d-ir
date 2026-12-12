"""Write an ACIS model as STEP from its converted exact bodies.

The STEP file is a flat assembly: one component per body, named after the
body. A solid is written as a solid. A body shown by its faces (a sheet, or
a body that did not close into a solid) is written as those faces, without a
volume; ``surfaces=False`` leaves such bodies out.

Bodies and faces carry the colour of their attributes. Every colour is given
to a solid or to a face.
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

from cad3d_ir_acis.errors import AcisExportError
from cad3d_ir_acis.importer import (
    AcisLimits,
    AcisSource,
    BodyRecord,
    classify,
    read_source,
)

_DEFAULT_NAME = "model"


@dataclass(frozen=True, slots=True)
class AcisStepResult:
    """What :func:`export_step` wrote.

    ``bodies`` counts the solids and ``surface_bodies`` the bodies written as
    faces. ``skipped`` lists the bodies that are not in the file with their
    reason.
    """

    path: Path
    byte_length: int
    schema: StepSchema
    unit: StepUnit
    kind: str
    bodies: int
    surface_bodies: int
    approximated_bodies: int
    skipped: tuple[tuple[str, str], ...]
    coloured_bodies: int = 0
    coloured_faces: int = 0


def _set_name(label: Any, name: str) -> None:
    """Name a label from a Python string (UTF-8, so non-ASCII names survive)."""
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name

    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))


def _paint(shape_tool: Any, color_tool: Any, label: Any, body: BodyRecord) -> int:
    """Colour the solids or the faces of a body's label; return the faces coloured.

    A colour on a compound does not reach the shapes inside it in the STEP
    file, so the colour of the body goes to each solid, or to each face of a
    body without solids.
    """
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.XCAFDoc import XCAFDoc_ColorSurf

    shape = body.shape
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    own = {
        index: colour
        for index, colour in body.face_colours.items()
        if colour != body.colour and 1 <= index <= faces.Extent()
    }
    if body.colour is not None:
        if shape.ShapeType() == TopAbs_SOLID:
            color_tool.SetColor(label, _rgba(body.colour), XCAFDoc_ColorSurf)
        elif body.solid:
            explorer = TopExp_Explorer(shape, TopAbs_SOLID)
            while explorer.More():
                solid = shape_tool.AddSubShape(label, explorer.Current())
                if not solid.IsNull():
                    color_tool.SetColor(solid, _rgba(body.colour), XCAFDoc_ColorSurf)
                explorer.Next()
        else:
            for index in range(1, faces.Extent() + 1):
                if index in own:
                    continue
                face = shape_tool.AddSubShape(label, faces.FindKey(index))
                if not face.IsNull():
                    color_tool.SetColor(face, _rgba(body.colour), XCAFDoc_ColorSurf)
    painted = 0
    for index, colour in own.items():
        face = shape_tool.AddSubShape(label, faces.FindKey(index))
        if face.IsNull():
            continue
        color_tool.SetColor(face, _rgba(colour), XCAFDoc_ColorSurf)
        painted += 1
    return painted


def export_step(
    src: Path | str | AcisSource,
    dst: Path | str,
    *,
    schema: StepSchema = "AP214",
    unit: StepUnit = "mm",
    name: str | None = None,
    surfaces: bool = True,
    limits: AcisLimits | None = None,
) -> AcisStepResult:
    """Write the converted bodies of a model as a STEP assembly.

    ``src`` may be a path or an :class:`AcisSource` read with conversion. The
    destination must not exist. Bodies that are not written are listed in
    ``skipped`` with their reason.
    """
    _validate(schema, unit)
    target = Path(dst)
    if target.exists():
        raise AcisExportError(f"destination already exists: {target}")
    source = src if isinstance(src, AcisSource) else read_source(src, limits=limits)
    if source.read_error is not None:
        raise AcisExportError(
            f"cq-acis could not read {source.path}: {source.read_error.message}"
        )
    if source.kernel_missing:
        raise AcisExportError(
            f"the bodies of {source.path} were not converted to OCCT: "
            "the geometry kernel is not installed"
        )
    classification = classify(source)
    written = [body for body in classification.converted if body.solid or surfaces]
    skipped = tuple(
        (body.label, body.reason or body.status)
        for body in classification.bodies
        if body not in written
    )
    if not written:
        raise AcisExportError(
            f"no body of {source.path} yielded a shape to write as STEP"
        )

    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    document = _new_document()
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(document.Main())
    coloured_bodies = 0
    coloured_faces = 0
    with quiet_occt():
        root = shape_tool.NewShape()
        _set_name(root, (name or source.path.stem or _DEFAULT_NAME).strip())
        counts: dict[str, int] = {}
        for body in written:
            label = shape_tool.AddShape(body.shape, False)
            _set_name(label, body.label)
            coloured_faces += _paint(shape_tool, color_tool, label, body)
            coloured_bodies += body.colour is not None
            from OCP.TopLoc import TopLoc_Location

            component = shape_tool.AddComponent(root, label, TopLoc_Location())
            counts[body.label] = counts.get(body.label, 0) + 1
            _set_name(component, f"{body.label}:{counts[body.label]}")
        shape_tool.UpdateAssemblies()
    byte_length = _write_document(
        document,
        target,
        schema=schema,
        unit=unit,
        tessellated=False,
        colors=bool(coloured_bodies or coloured_faces),
    )
    return AcisStepResult(
        path=target,
        byte_length=byte_length,
        schema=schema,
        unit=unit,
        kind=source.kind,
        bodies=sum(body.solid for body in written),
        surface_bodies=sum(not body.solid for body in written),
        approximated_bodies=sum(not body.exact for body in written),
        skipped=skipped,
        coloured_bodies=coloured_bodies,
        coloured_faces=coloured_faces,
    )


__all__ = ["STEP_SCHEMAS", "STEP_UNITS", "AcisStepResult", "export_step"]
