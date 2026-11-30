"""STEP (AP203 / AP214 / AP242) to cad3d-ir mapping through Open CASCADE XDE."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from cad3d_ir import (
    ImportDiagnostic,
    ImportResult,
    SourceDependency,
    SourceDocument,
    validate_package,
)
from cad3d_ir.constants import CURRENT_IR_VERSION
from cad3d_ir.importers import ImportOptions
from cad3d_ir.io import ResourceWriter
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Standard import Standard_Failure
from OCP.StepAP214 import StepAP214_AppliedExternalIdentificationAssignment
from OCP.StepBasic import StepBasic_DocumentFile, StepBasic_SourceItem
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPConstruct import STEPConstruct_ExternRefs
from OCP.STEPControl import STEPControl_Controller
from OCP.TCollection import TCollection_ExtendedString, TCollection_HAsciiString
from OCP.TColStd import TColStd_SequenceOfAsciiString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_ChildIterator

from cad3d_ir_step.encoding import RAW_CODEPAGE, decode_raw, detect_codepage
from cad3d_ir_step.errors import (
    StepReadError,
    UnsupportedIRVersionError,
    UnsupportedStepSchemaError,
)
from cad3d_ir_step.header import inspect_step_header
from cad3d_ir_step.xde import (
    XdeTransfer,
    hash_file,
    make_id,
    map_xde,
    mesh_settings_from,
    package_statistics,
    read_xde,
    unit_diagnostics,
    unsupported_feature_diagnostics,
)

_EXTERNAL_REFERENCE_SAMPLE = 50
_CODEPAGE_PARAMETER = "read.step.codepage"
_PATH_SEPARATORS = re.compile(r"[\\/]")


def _sequence_values(sequence: Any) -> tuple[str, ...]:
    return tuple(
        sequence.Value(index).ToCString() for index in range(1, sequence.Length() + 1)
    )


def _text(value: Any) -> str:
    """The text of an OCCT string handle; an unset handle is the empty string."""
    return "" if value is None else value.ToCString().strip()


def _source_identifier(source: Any) -> str:
    """The identifier (a location or file name) of an ``EXTERNAL_SOURCE``."""
    if source is None:
        return ""
    item = source.SourceId()
    if item.IsNull():
        return ""
    string = getattr(item.Value(), "String", None)
    return (string() or "").strip() if string is not None else ""


def _disable_external_references(reader: Any) -> tuple[str, ...]:
    """Blank the external file names of a read STEP model; return what they were.

    A STEP file can keep the geometry of its products in other files and name
    them (AP214 external references). OCCT opens every such file while it
    transfers the model, relative to the directory of the file being read or
    wherever an absolute or ``..`` path points, and has no switch for it. The
    names are therefore taken out of the in-memory model between the read and
    the transfer, so the importer reads the one file it was given and nothing
    the file points to. The names are read from the entities themselves:
    asking OCCT for them would already probe the file system.
    """
    session = reader.Reader().WS()
    references = STEPConstruct_ExternRefs(session)
    references.LoadExternRefs()
    if references.NbExternRefs() == 0:
        return ()

    model = session.Model()
    assigned: list[str] = []
    documents: list[str] = []
    for index in range(1, model.NbEntities() + 1):
        entity = model.Value(index)
        if isinstance(entity, StepAP214_AppliedExternalIdentificationAssignment):
            source = entity.Source()
            assigned.append(_text(entity.AssignedId()) or _source_identifier(source))
            entity.SetAssignedId(TCollection_HAsciiString(""))
            if source is not None:
                source.SetSourceId(StepBasic_SourceItem())
        elif isinstance(entity, StepBasic_DocumentFile):
            documents.append(_text(entity.Id()) or _text(entity.Name()))
            entity.SetId(TCollection_HAsciiString(""))
            entity.SetName(TCollection_HAsciiString(""))

    # Ask OCCT what it would open now; an empty name is skipped by its transfer.
    remaining = STEPConstruct_ExternRefs(session)
    remaining.LoadExternRefs()
    if any(
        remaining.FileName(index) for index in range(1, remaining.NbExternRefs() + 1)
    ):
        raise StepReadError(
            "the STEP file names external files in a form that could not be "
            "disabled; it was not transferred"
        )
    names = assigned if any(assigned) else documents
    return tuple(dict.fromkeys(name for name in names if name))


def _file_name(reference: str) -> str:
    """The last path component of a declared reference (either separator)."""
    return _PATH_SEPARATORS.split(reference.rstrip("\\/"))[-1] or reference


def _transfer_step(path: Path, document: Any) -> XdeTransfer:
    STEPControl_Controller.Init_s()
    # Strings written in a code page instead of the Part 21 escapes: the file
    # is read with a code page that keeps their bytes, and the names are then
    # decoded from the code page the bytes point to. The OCCT setting is
    # process-wide, so it is put back once this file is transferred.
    codepage = detect_codepage(path)
    if codepage is None:
        return _transfer_step_document(path, document)
    previous = Interface_Static.CVal_s(_CODEPAGE_PARAMETER)
    if not Interface_Static.SetCVal_s(_CODEPAGE_PARAMETER, RAW_CODEPAGE):
        return _transfer_step_document(path, document)
    try:
        transfer = _transfer_step_document(path, document)
    finally:
        Interface_Static.SetCVal_s(_CODEPAGE_PARAMETER, previous)
    _decode_names(document, codepage)
    return replace(
        transfer,
        text_codepage=codepage,
        external_references=tuple(
            decode_raw(name, codepage) for name in transfer.external_references
        ),
    )


def _decode_names(document: Any, codepage: str) -> None:
    """Rewrite every name of the document from the raw bytes it was read as."""
    identifier = TDataStd_Name.GetID_s()
    iterator = TDF_ChildIterator(document.Main(), True)
    while iterator.More():
        label = iterator.Value()
        # Asking a label for an attribute it does not have crashes in OCP.
        if label.IsAttribute(identifier):
            attribute = TDataStd_Name()
            label.FindAttribute(identifier, attribute)
            raw = attribute.Get().ToExtString()
            text = decode_raw(raw, codepage)
            if text != raw:
                TDataStd_Name.Set_s(label, TCollection_ExtendedString(text, True))
        iterator.Next()


def _transfer_step_document(path: Path, document: Any) -> XdeTransfer:
    # AP242 tessellated geometry (TRIANGULATED_FACE etc.) becomes faces that
    # carry a triangulation and no surface. OCCT 7.9 reads it by default; set
    # it explicitly so a different default does not silently drop such files.
    Interface_Static.SetIVal_s("read.step.tessellated", 1)
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    reader.SetLayerMode(True)
    reader.SetPropsMode(True)
    reader.SetGDTMode(True)
    reader.SetMatMode(True)
    reader.SetViewMode(True)

    status = reader.ReadFile(str(path))
    if status != IFSelect_RetDone:
        raise StepReadError(f"OCCT failed to read STEP file ({status}): {path}")
    external_references = _disable_external_references(reader)

    lengths = TColStd_SequenceOfAsciiString()
    angles = TColStd_SequenceOfAsciiString()
    solid_angles = TColStd_SequenceOfAsciiString()
    reader.Reader().FileUnits(lengths, angles, solid_angles)
    source_length_units = _sequence_values(lengths)

    # OCCT defines 1.0 as one millimetre for the transfer system unit.
    # Setting it explicitly avoids dependence on process-global unit settings.
    reader.ChangeReader().SetSystemLengthUnit(1.0)
    if not reader.Transfer(document):
        raise StepReadError(f"OCCT failed to transfer STEP data into XDE: {path}")
    return XdeTransfer(
        source_length_units=source_length_units,
        external_references=external_references,
    )


class StepImporter:
    """Importer for STEP Part 21 files (AP203, AP214, AP242) using OCCT XDE.

    ``require_ap242`` restores the 0.1 behaviour of rejecting other schemas
    before any geometry is transferred. ``body_mesh_resources`` controls
    whether, in addition to the package-level visualization, every part body
    also gets its own ``mesh`` representation resource when display meshes
    are requested.
    """

    format_name = "step"
    suffixes = frozenset({".step", ".stp", ".p21"})

    def __init__(
        self,
        *,
        require_ap242: bool = False,
        body_mesh_resources: bool = True,
    ) -> None:
        self.require_ap242 = require_ap242
        self.body_mesh_resources = body_mesh_resources

    def probe(self, path: Path) -> float:
        """Return a bounded confidence score without transferring geometry."""
        try:
            header = inspect_step_header(path)
        except OSError:
            return 0.0

        score = 0.0
        if path.suffix.lower() in self.suffixes:
            score += 0.15
        if header.is_part21:
            score += 0.55
        if header.schemas:
            score += 0.1
        if header.is_ap242:
            score += 0.2
        elif header.schemas:
            score += 0.1
        return min(score, 1.0)

    def import_file(
        self,
        path: Path,
        *,
        options: ImportOptions,
        resources: ResourceWriter,
    ) -> ImportResult:
        """Read one STEP file and map its resolved XDE graph to common IR."""
        source_path = Path(path)
        if options.ir_version != CURRENT_IR_VERSION:
            raise UnsupportedIRVersionError(
                f"cad3d-ir-step supports IR {CURRENT_IR_VERSION}, "
                f"not {options.ir_version}"
            )
        if not source_path.is_file():
            raise StepReadError(f"STEP source is not a file: {source_path}")

        header = inspect_step_header(source_path)
        if not header.is_part21:
            raise StepReadError(f"not a STEP Part 21 file: {source_path}")
        if self.require_ap242 and not header.is_ap242:
            declared = ", ".join(header.schemas) if header.schemas else "none"
            raise UnsupportedStepSchemaError(
                f"AP242 import was required but the FILE_SCHEMA is {declared}"
            )

        source_digest, source_size = hash_file(source_path)
        source_id = f"source-step-{source_digest[:12]}"
        source = SourceDocument(
            id=source_id,
            name=source_path.name,
            format="step-ap242" if header.is_ap242 else "step",
            version=" | ".join(header.schemas) or None,
            uri=source_path.name,
            sha256=source_digest,
            properties={"step_schemas": list(header.schemas)},
        )

        diagnostics: list[ImportDiagnostic] = []
        if not header.is_ap242:
            diagnostics.append(
                ImportDiagnostic(
                    code="STEP_SCHEMA_NOT_AP242",
                    severity="info",
                    action="preserved",
                    message=(
                        "The STEP file declares a schema other than AP242; product "
                        "structure, names and colours were read as available."
                    ),
                    source_document_id=source_id,
                    details={"schemas": list(header.schemas)},
                )
            )

        try:
            xde = read_xde(source_path, transfer=_transfer_step)
            try:
                external_references = xde.external_references
                source = source.model_copy(
                    update={
                        "properties": {
                            **source.properties,
                            "source_length_units": list(xde.source_length_units),
                            "occt_system_length_unit_mm": 1.0,
                        },
                        "dependencies": [
                            SourceDependency(
                                id=make_id(
                                    "dependency",
                                    _file_name(reference),
                                    f"{source_id}:{reference}",
                                ),
                                name=_file_name(reference),
                                uri=reference,
                                kind="component",
                                required=True,
                            )
                            for reference in external_references
                        ],
                    }
                )
                if external_references:
                    diagnostics.append(
                        ImportDiagnostic(
                            code="STEP_EXTERNAL_REFERENCES_NOT_READ",
                            severity="warning",
                            action="unresolved",
                            message=(
                                f"The STEP file keeps geometry in "
                                f"{len(external_references)} other files, which "
                                "are not opened; the products they define are "
                                "empty in this import."
                            ),
                            source_document_id=source_id,
                            details={
                                "count": len(external_references),
                                "references": [
                                    _file_name(reference)
                                    for reference in external_references[
                                        :_EXTERNAL_REFERENCE_SAMPLE
                                    ]
                                ],
                            },
                        )
                    )
                if xde.text_codepage is not None:
                    diagnostics.append(
                        ImportDiagnostic(
                            code="STEP_TEXT_CODEPAGE_ASSUMED",
                            severity="info",
                            action="normalized",
                            message=(
                                "The strings of the STEP file are written in a "
                                "code page instead of the Part 21 escapes; they "
                                f"were read as {xde.text_codepage}, which is a "
                                "guess from their bytes."
                            ),
                            source_document_id=source_id,
                            details={"codepage": xde.text_codepage},
                        )
                    )
                text_codepage = xde.text_codepage
                package = map_xde(
                    xde,
                    source=source,
                    source_digest=source_digest,
                    resources=resources,
                    diagnostics=diagnostics,
                    options=options,
                    prefix="STEP",
                    resource_properties={"step_schemas": list(header.schemas)},
                    mesh_settings=mesh_settings_from(
                        options, body_resources=self.body_mesh_resources
                    ),
                )
            finally:
                xde.close()
        except Standard_Failure as exc:
            raise StepReadError(
                f"OCCT failed while importing {source_path}: {exc}"
            ) from exc

        diagnostics.extend(
            unsupported_feature_diagnostics(
                source_id=source_id,
                counts=xde.unsupported_counts,
                prefix="STEP",
            )
        )
        diagnostics.extend(
            unit_diagnostics(
                source_id=source_id,
                source_length_units=xde.source_length_units,
                prefix="STEP",
            )
        )

        if options.validate:
            validate_package(package)

        statistics: dict[str, Any] = {
            "source_byte_length": source_size,
            "source_length_units": list(xde.source_length_units),
            "step_schemas": list(header.schemas),
            "external_references": len(external_references),
            "text_codepage": text_codepage,
            **package_statistics(package),
        }
        return ImportResult(
            package=package,
            diagnostics=diagnostics,
            statistics=statistics,
        )
