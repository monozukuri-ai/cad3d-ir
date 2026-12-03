"""Autodesk Fusion design (F3D / F3Z) importer for cad3d-ir through buildf3d."""

from cad3d_ir_fusion.errors import (
    FusionExportError,
    FusionImportError,
    FusionReadError,
    UnsupportedIRVersionError,
)
from cad3d_ir_fusion.export import FusionStepResult, export_step
from cad3d_ir_fusion.importer import (
    ADAPTER_NAME,
    ADAPTER_VERSION,
    SIGNATURE,
    SOURCE_FORMATS,
    BodyRecord,
    Classification,
    FusionImporter,
    FusionSource,
    Instance,
    Placement,
    PreviewImage,
    buildf3d_version,
    classify,
    cq_acis_version,
    instances,
    is_zip_archive,
    map_source,
    placements,
    read_source,
)

__version__ = ADAPTER_VERSION

__all__ = [
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "SIGNATURE",
    "SOURCE_FORMATS",
    "BodyRecord",
    "Classification",
    "FusionExportError",
    "FusionImportError",
    "FusionImporter",
    "FusionReadError",
    "FusionSource",
    "FusionStepResult",
    "Instance",
    "Placement",
    "PreviewImage",
    "UnsupportedIRVersionError",
    "__version__",
    "buildf3d_version",
    "classify",
    "cq_acis_version",
    "export_step",
    "instances",
    "is_zip_archive",
    "map_source",
    "placements",
    "read_source",
]
