"""ACIS and ShapeManager model (SAT / SAB / SMT / SMB) importer for cad3d-ir."""

from cad3d_ir_acis.errors import (
    AcisExportError,
    AcisImportError,
    AcisReadError,
    UnsupportedIRVersionError,
)
from cad3d_ir_acis.export import AcisStepResult, export_step
from cad3d_ir_acis.importer import (
    ACIS_BINARY_SIGNATURE,
    ADAPTER_NAME,
    ADAPTER_VERSION,
    ASM_BINARY_SIGNATURE,
    SOURCE_FORMAT,
    SOURCE_KINDS,
    SUFFIXES,
    AcisImporter,
    AcisLimits,
    AcisSource,
    BodyRecord,
    Classification,
    classify,
    cq_acis_version,
    display_hex,
    linear_colour,
    map_source,
    read_source,
    sniff,
)

__version__ = ADAPTER_VERSION

__all__ = [
    "ACIS_BINARY_SIGNATURE",
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "ASM_BINARY_SIGNATURE",
    "SOURCE_FORMAT",
    "SOURCE_KINDS",
    "SUFFIXES",
    "AcisExportError",
    "AcisImportError",
    "AcisImporter",
    "AcisLimits",
    "AcisReadError",
    "AcisSource",
    "AcisStepResult",
    "BodyRecord",
    "Classification",
    "UnsupportedIRVersionError",
    "__version__",
    "classify",
    "cq_acis_version",
    "display_hex",
    "export_step",
    "linear_colour",
    "map_source",
    "read_source",
    "sniff",
]
