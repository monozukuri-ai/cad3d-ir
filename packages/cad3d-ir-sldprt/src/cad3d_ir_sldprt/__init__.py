"""SOLIDWORKS part (SLDPRT) importer for cad3d-ir through sldkit display meshes."""

from cad3d_ir_sldprt.display import DisplayGlb, build_display_glb
from cad3d_ir_sldprt.errors import (
    SldprtImportError,
    SldprtReadError,
    UnsupportedDocumentKindError,
    UnsupportedIRVersionError,
)
from cad3d_ir_sldprt.importer import (
    ADAPTER_VERSION,
    SldprtImporter,
    SldprtSource,
    read_source,
    solidworks_year_estimate,
)
from cad3d_ir_sldprt.preview import PreviewImage, preview_image
from cad3d_ir_sldprt.sketches import (
    Sketch,
    SketchArc,
    SketchLine,
    SketchScan,
    read_sketches,
    scan_sketch_records,
)
from cad3d_ir_sldprt.stored_bodies import (
    StoredBodyStream,
    read_stored_body_streams,
    stored_body_candidates,
)

__version__ = ADAPTER_VERSION

__all__ = [
    "DisplayGlb",
    "PreviewImage",
    "Sketch",
    "SketchArc",
    "SketchLine",
    "SketchScan",
    "SldprtImportError",
    "SldprtImporter",
    "SldprtReadError",
    "SldprtSource",
    "StoredBodyStream",
    "UnsupportedDocumentKindError",
    "UnsupportedIRVersionError",
    "__version__",
    "build_display_glb",
    "preview_image",
    "read_sketches",
    "read_source",
    "read_stored_body_streams",
    "scan_sketch_records",
    "solidworks_year_estimate",
    "stored_body_candidates",
]
