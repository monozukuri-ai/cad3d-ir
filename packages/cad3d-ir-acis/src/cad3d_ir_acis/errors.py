"""Public exceptions raised by the ACIS adapter."""


class AcisImportError(ValueError):
    """Base class for deterministic ACIS import failures."""


class AcisReadError(AcisImportError):
    """Raised when the source is not a readable ACIS or ShapeManager model."""


class UnsupportedIRVersionError(AcisImportError):
    """Raised when the adapter cannot produce the requested IR version."""


class AcisExportError(AcisImportError):
    """Raised when an ACIS model cannot be written as STEP."""
