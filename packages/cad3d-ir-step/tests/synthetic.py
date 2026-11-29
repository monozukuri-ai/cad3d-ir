"""Small STEP assemblies written at test time from primitive boxes and cylinders.

Nothing here is read from a fixture file: every document is built in memory
with OCCT XDE and written into the test's temporary directory.
"""

from __future__ import annotations

from pathlib import Path

from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Trsf, gp_Vec
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_Controller, STEPControl_StepModelType
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

# The file names OCCT gives the part files of a multi-file write with the
# prefix ``part_`` (one per part definition of :func:`nested_document`).
EXTERNAL_PART_FILES = ("part_Frame.stp", "part_Bolt.stp", "part_Nut.stp")


def _set_name(label: object, name: str) -> None:
    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))


def _location(x: float, y: float, z: float) -> TopLoc_Location:
    transform = gp_Trsf()
    transform.SetTranslationPart(gp_Vec(x, y, z))
    return TopLoc_Location(transform)


def nested_document() -> TDocStd_Document:
    """An assembly whose sub-assembly ``SubA`` is placed twice.

    ``Top`` holds ``Frame:1``, ``SubA:1`` and ``SubA:2``; ``SubA`` holds
    ``Bolt:1``, ``Bolt:2`` and ``Inner:1``; ``Inner`` holds ``Nut:1``. That is
    seven component placements in the file and eleven once the two ``SubA``
    placements are expanded.
    """
    application = XCAFApp_Application.GetApplication_s()
    document = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    application.InitDocument(document)
    tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
    # Automatic naming is a process-wide switch: the names below are set by
    # hand, and the switch is put back so later imports name their labels.
    automatic = XCAFDoc_ShapeTool.AutoNaming_s()
    XCAFDoc_ShapeTool.SetAutoNaming_s(False)
    try:
        _fill(tool)
    finally:
        XCAFDoc_ShapeTool.SetAutoNaming_s(automatic)
    return document


def _fill(tool: XCAFDoc_ShapeTool) -> None:
    top = tool.NewShape()
    _set_name(top, "Top")
    frame = tool.AddShape(BRepPrimAPI_MakeBox(100.0, 60.0, 5.0).Shape(), False)
    _set_name(frame, "Frame")
    bolt = tool.AddShape(BRepPrimAPI_MakeCylinder(3.0, 20.0).Shape(), False)
    _set_name(bolt, "Bolt")
    nut = tool.AddShape(BRepPrimAPI_MakeBox(8.0, 8.0, 4.0).Shape(), False)
    _set_name(nut, "Nut")
    inner = tool.NewShape()
    _set_name(inner, "Inner")
    _set_name(tool.AddComponent(inner, nut, _location(0.0, 0.0, 20.0)), "Nut:1")
    sub = tool.NewShape()
    _set_name(sub, "SubA")
    _set_name(tool.AddComponent(sub, bolt, _location(0.0, 0.0, 0.0)), "Bolt:1")
    _set_name(tool.AddComponent(sub, bolt, _location(15.0, 0.0, 0.0)), "Bolt:2")
    _set_name(tool.AddComponent(sub, inner, _location(0.0, 0.0, 0.0)), "Inner:1")
    _set_name(tool.AddComponent(top, frame, _location(0.0, 0.0, 0.0)), "Frame:1")
    _set_name(tool.AddComponent(top, sub, _location(10.0, 10.0, 5.0)), "SubA:1")
    _set_name(tool.AddComponent(top, sub, _location(60.0, 10.0, 5.0)), "SubA:2")
    tool.UpdateAssemblies()


def write_step(
    document: TDocStd_Document,
    output: Path,
    *,
    schema: str = "AP242DIS",
    part_prefix: str | None = None,
) -> None:
    """Write ``document`` to ``output``.

    With ``part_prefix`` the parts go to their own files beside ``output``
    (named ``<prefix><part name>.stp``) and ``output`` refers to them by name:
    an AP214 assembly with external references.
    """
    STEPControl_Controller.Init_s()
    previous = Interface_Static.CVal_s("write.step.schema")
    if not Interface_Static.SetCVal_s("write.step.schema", schema):
        raise RuntimeError(f"OCCT rejected the STEP schema {schema}")
    try:
        writer = STEPCAFControl_Writer()
        writer.SetNameMode(True)
        writer.SetColorMode(True)
        mode = STEPControl_StepModelType.STEPControl_AsIs
        transferred = (
            writer.Transfer(document, mode)
            if part_prefix is None
            else writer.Transfer(document, mode, part_prefix)
        )
        if not transferred:
            raise RuntimeError("OCCT failed to transfer the document for writing")
        if writer.Write(str(output)) != IFSelect_RetDone:
            raise RuntimeError(f"OCCT failed to write {output}")
    finally:
        if previous:
            Interface_Static.SetCVal_s("write.step.schema", previous)
