"""Public exceptions raised by the Fusion adapter."""


class FusionImportError(ValueError):
    """Base class for deterministic F3D / F3Z import failures."""


class FusionReadError(FusionImportError):
    """Raised when the source is not a readable Fusion archive."""


class UnsupportedIRVersionError(FusionImportError):
    """Raised when the adapter cannot produce the requested IR version."""


class FusionExportError(FusionImportError):
    """Raised when a Fusion design cannot be written as STEP."""
