"""Write a Fusion design as STEP from its converted exact bodies.

The solids are the current bodies of the design as cq-acis converts them,
placed where the shown occurrences put them. The STEP file is a flat assembly:
one component per placed body, named after the body. Hidden occurrences and
hidden bodies are left out, and appearances are not read, so the file carries
no colours.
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


def _set_name(label: Any, name: str) -> None:
    """Name a label from a Python string (UTF-8, so non-ASCII names survive)."""
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDataStd import TDataStd_Name

    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))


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
    ``skipped`` with their reason.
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

    from OCP.BRep import BRep_Builder
    from OCP.TDF import TDF_Label, TDF_LabelSequence
    from OCP.TopoDS import TopoDS_Compound
    from OCP.XCAFDoc import XCAFDoc_DocumentTool

    document = _new_document()
    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    with quiet_occt():
        builder = BRep_Builder()
        compound = TopoDS_Compound()
        builder.MakeCompound(compound)
        for item in placed:
            builder.Add(
                compound, item.body.shape.Moved(location_from_matrix(item.matrix))
            )
        root = shape_tool.AddShape(compound, True)
        _set_name(root, (name or source.path.stem or _DEFAULT_NAME).strip())
        components = TDF_LabelSequence()
        shape_tool.GetComponents_s(root, components)
        counts: dict[str, int] = {}
        for position in range(1, min(components.Length(), len(placed)) + 1):
            item = placed[position - 1]
            component = components.Value(position)
            referred = TDF_Label()
            if shape_tool.GetReferredShape_s(component, referred):
                _set_name(referred, item.label)
            counts[item.label] = counts.get(item.label, 0) + 1
            _set_name(component, f"{item.label}:{counts[item.label]}")
    byte_length = _write_document(
        document, target, schema=schema, unit=unit, tessellated=False, colors=False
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
    )


__all__ = ["STEP_SCHEMAS", "STEP_UNITS", "FusionStepResult", "export_step"]
