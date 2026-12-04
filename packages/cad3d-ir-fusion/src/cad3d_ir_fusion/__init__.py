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
    CanvasRecord,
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
from cad3d_ir_fusion.pictures import (
    Picture,
    add_pictures,
    package_pictures,
    show_pictures,
)

__version__ = ADAPTER_VERSION

__all__ = [
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "SIGNATURE",
    "SOURCE_FORMATS",
    "BodyRecord",
    "CanvasRecord",
    "Classification",
    "FusionExportError",
    "FusionImportError",
    "FusionImporter",
    "FusionReadError",
    "FusionSource",
    "FusionStepResult",
    "Instance",
    "Picture",
    "Placement",
    "PreviewImage",
    "UnsupportedIRVersionError",
    "__version__",
    "add_pictures",
    "buildf3d_version",
    "classify",
    "cq_acis_version",
    "export_step",
    "instances",
    "is_zip_archive",
    "map_source",
    "package_pictures",
    "placements",
    "read_source",
    "show_pictures",
]
