"""Autodesk Fusion design (F3D / F3Z) importer for cad3d-ir.

buildf3d reads the archive, the component tree and the placement of every
occurrence, with the linked documents of an F3Z expanded in place. cq-acis
converts the ASM bodies the shown components hold into exact OCCT shapes. The
adapter writes one glTF binary with the same conventions as the STEP adapter:
one node per shown occurrence and one node per body.

A Fusion design stores lengths in centimetres; the package is in millimetres.
Hidden occurrences and hidden bodies are left out of the visualization.

A body that does not close into a solid is shown by its faces: a surface body
of the design, and a body of which a face could not be built or of which the
faces do not sew into a closed shell. Such a body has no volume, and the faces
that could not be built are counted.

Colours follow the appearances of the design. A placed body takes the
appearance applied to the body, else the one applied to the nearest
occurrence above it, else the one of its physical material; buildf3d resolves
that order. Faces with an appearance of their own keep it. Only the colour of
an appearance is read: its texture and transparency are not.

Canvases, the images a design places on a plane of a component (the artwork on
the two sides of a board, a reference picture), are shown as pictures of the
visualization; see :mod:`cad3d_ir_fusion.pictures`. They are not geometry and
are not part of the B-rep or of a STEP export.
"""

from __future__ import annotations

import dataclasses
import hashlib
import math
import re
import struct
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal

from cad3d_ir import validate_package
from cad3d_ir.constants import CURRENT_IR_VERSION
from cad3d_ir.diagnostics import ImportDiagnostic, ImportResult
from cad3d_ir.importers import ImportOptions
from cad3d_ir.io.resources import ResourceWriter
from cad3d_ir.mesh import GLB_ENCODING, GLB_MEDIA_TYPE
from cad3d_ir.model import (
    BBox3,
    Body,
    CadPackage,
    Configuration,
    CoordinateSystem,
    GeometryRepresentation,
    Occurrence,
    ProductDefinition,
    RepresentationDerivation,
    RootSelection,
    SourceDocument,
    SourceRef,
    Transform,
    UnitSystem,
    Visualization,
)
from cad3d_ir_step.shapes import (
    IDENTITY,
    Bounds,
    GlbNode,
    Matrix4,
    Rgba,
    brep_bytes,
    build_glb,
    diagonal,
    matmul,
    merge_bounds,
    transform_bounds,
)

from cad3d_ir_fusion.errors import (
    FusionImportError,
    FusionReadError,
    UnsupportedIRVersionError,
)

from .pictures import ImageInfo, image_info, image_problem

ADAPTER_NAME = "cad3d-ir-fusion"
ADAPTER_VERSION = "0.1.4"
SOURCE_FORMATS = ("f3d", "f3z")
BREP_MEDIA_TYPE = "application/vnd.opencascade.brep"
BREP_ENCODING = "occt-brep-ascii-v1"
# F3D and F3Z are ZIP archives.
SIGNATURE = b"PK\x03\x04"
SOURCE_UNIT = "cm"
TARGET_UNIT = "mm"
SOURCE_TO_TARGET = 10.0
#: Up direction and viewing direction of the front view of a design that is
#: modelled Y up.
Y_UP = ((0.0, 1.0, 0.0), (0.0, 0.0, -1.0))

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SHEET_CODES = frozenset({"geometry.shell_open", "geometry.sewing_no_shell"})
#: What a face of the next body is taken to cost, as a multiple of what the
#: faces converted so far have cost on average. A face that cannot be built is
#: tried in several ways, and faces on spline surfaces take several times as
#: long as planar ones.
_ESTIMATE_MARGIN = 2.0
#: The faces that must have been converted before their cost is used to judge
#: the next body.
_ESTIMATE_MIN_FACES = 100
_MAX_PREVIEW_PIXELS = 50_000_000
# Names Fusion gives a design that was never saved; the file name says more.
_PLACEHOLDER_NAMES = frozenset({"", "(unsaved)"})

BodyKey = tuple[str, int]
CanvasKey = tuple[str, int]
Vec3 = tuple[float, float, float]
#: The images of the canvases of one design, together.
MAX_PICTURE_BYTES = 64 * 1024 * 1024


def _version(distribution: str) -> str:
    try:
        return version(distribution)
    except PackageNotFoundError:  # pragma: no cover - editable checkouts
        return "unknown"


def buildf3d_version() -> str:
    return _version("buildf3d")


def cq_acis_version() -> str:
    return _version("cq-acis")


def _kit() -> Any:
    try:
        import buildf3d
    except ImportError as exc:
        raise FusionImportError(
            "cad3d-ir-fusion needs buildf3d, which requires Python 3.11 or later"
        ) from exc
    return buildf3d


def slug(value: str) -> str:
    text = _SLUG_RE.sub("-", value.casefold()).strip("-")
    return text[:48] or "model"


def hash_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    length = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            length += len(chunk)
    return digest.hexdigest(), length


def _iter_bytes(payload: bytes, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    for start in range(0, len(payload), chunk_size):
        yield payload[start : start + chunk_size]


def is_zip_archive(head: bytes) -> bool:
    """Whether ``head`` starts a ZIP archive (every F3D and F3Z)."""
    return head.startswith(SIGNATURE)


def _short(reason: Any) -> str:
    text = " ".join(str(reason).split())
    return text if len(text) <= 160 else text[:157] + "..."


@dataclass(frozen=True, slots=True)
class Failure:
    """A reader failure reduced to a code and its message."""

    code: str
    message: str

    @property
    def limit(self) -> bool:
        return self.code.startswith("limit.")

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def _failure(exc: BaseException, default: str) -> Failure:
    code = getattr(exc, "code", None)
    message = getattr(exc, "message", None) or str(exc)
    return Failure(str(code) if code else default, _short(message))


@dataclass(frozen=True, slots=True)
class PreviewImage:
    """The preview image the design stores, as a complete image file."""

    media_type: str
    suffix: str
    data: bytes
    width: int | None
    height: int | None


def linear_colour(value: Any) -> Rgba | None:
    """A display (sRGB) RGBA of the design as the linear RGBA glTF and OCCT hold."""
    if value is None:
        return None
    try:
        red, green, blue, alpha = (float(item) for item in value)
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in (red, green, blue, alpha)):
        return None

    def channel(item: float) -> float:
        item = min(max(item, 0.0), 1.0)
        if item <= 0.04045:
            return item / 12.92
        return ((item + 0.055) / 1.055) ** 2.4

    return (channel(red), channel(green), channel(blue), min(max(alpha, 0.0), 1.0))


def display_hex(colour: Rgba) -> str:
    """``#rrggbb`` of a linear colour, as the design shows it."""

    def channel(item: float) -> int:
        item = min(max(item, 0.0), 1.0)
        shown = 12.92 * item if item <= 0.0031308 else 1.055 * item ** (1 / 2.4) - 0.055
        return round(min(max(shown, 0.0), 1.0) * 255)

    return "#{:02x}{:02x}{:02x}".format(*(channel(item) for item in colour[:3]))


# Name of the ASM attribute that gives a face the key of its appearance.
_FACE_APPEARANCE_ATTRIBUTE = "NEUTRON_Material_attrib_def"
_ATTRIBUTE_CHAIN_LIMIT = 256


def _face_appearance_key(model: Any, face_index: int) -> str | None:
    """Key of the appearance that an ASM face carries in its attributes."""
    entities = model.entities
    try:
        face = entities[face_index]
        attribute = getattr(face, "raw", face).attributes
        for _ in range(_ATTRIBUTE_CHAIN_LIMIT):
            if attribute.is_null:
                return None
            entity = entities[attribute.index]
            raw = getattr(entity, "raw", entity)
            values = raw.values
            if (
                str(raw.type_name).startswith("ATTRIB_CUSTOM")
                and len(values) >= 6
                and values[3] == _FACE_APPEARANCE_ATTRIBUTE
                and isinstance(values[-1], str)
            ):
                return values[-1].lower()
            attribute = values[0]
    except (AttributeError, IndexError, TypeError):
        return None
    return None


@dataclass(slots=True)
class BodyRecord:
    """One shown body with its converted shape and outcome.

    ``status`` is ``converted`` (a valid solid), ``sheet`` (the faces of a
    body that encloses no volume), ``faces`` (the faces that could be built
    of a body that did not close into a solid), ``unsupported`` (geometry the
    converter does not build), ``failed``, ``skipped`` (a body that did not
    close into a solid, whose faces were not built within the time allowed) or
    ``missing`` (the design names no readable ASM body for it). Only the first
    three have a ``shape``; it is in the frame of the component, in
    millimetres. ``solid_code`` keeps the converter code of a failed attempt
    to convert the body as a solid.
    """

    index: int
    document_id: str
    body_id: int
    name: str | None
    blob_member: str | None
    blob_key: int | None
    shape: Any | None = None
    status: str = "missing"
    code: str | None = None
    reason: str | None = None
    solid_code: str | None = None
    #: Faces the ASM body stores, and those of them that are in the shape.
    stored_faces: int = 0
    face_count: int = 0
    #: Faces that could not be built, of a body shown by its faces.
    missing_faces: int = 0
    #: Converter codes of the faces that could not be built, with their counts.
    missing_reasons: dict[str, int] = field(default_factory=dict)
    volume_mm3: float | None = None
    area_mm2: float | None = None
    bounds: Bounds | None = None
    approximations: tuple[dict[str, Any], ...] = ()
    material_name: str | None = None
    #: Linear colour of each face appearance of the body, by appearance key.
    face_palette: dict[str, Rgba] = field(default_factory=dict)
    #: Appearance key of the faces that carry one, by ``TopExp.MapShapes`` index.
    face_keys: dict[int, str] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"body-{self.index}"

    @property
    def face_colours(self) -> dict[int, Rgba]:
        """Linear colour of the faces with an appearance of their own."""
        return {
            index: self.face_palette[key]
            for index, key in self.face_keys.items()
            if key in self.face_palette
        }

    @property
    def label(self) -> str:
        return (self.name or "").strip() or f"Body_{self.index + 1}"

    @property
    def exact(self) -> bool:
        """No stored B-spline fit stands in for the body's geometry."""
        return not self.approximations

    @property
    def solid(self) -> bool:
        """The shape is a valid solid, not the faces of a body without a volume."""
        return self.status == "converted"

    @property
    def reason_key(self) -> str | None:
        return self.code


@dataclass(slots=True)
class CanvasRecord:
    """One canvas of a design: an image on a plane of its component."""

    document_id: str
    canvas_id: int
    name: str
    #: Lower left, lower right, upper left and upper right corner in the frame
    #: of the component (millimetres).
    corners: tuple[Vec3, Vec3, Vec3, Vec3]
    opacity: float
    image_name: str | None
    image: bytes | None = None
    info: ImageInfo | None = None
    #: Why the canvas is not shown, when it is not.
    reason: str | None = None


@dataclass(slots=True)
class FusionSource:
    """One Fusion archive as buildf3d reads it and cq-acis converts its bodies."""

    path: Path
    digest: str
    byte_length: int
    archive: Any | None
    assembly: Any | None
    read_error: Failure | None
    bodies: dict[BodyKey, BodyRecord]
    kernel_missing: bool
    thumbnail: PreviewImage | None
    read_seconds: float
    convert_seconds: float
    #: Canvases that a shown component places, by document and canvas ID.
    canvases: dict[CanvasKey, CanvasRecord] = field(default_factory=dict)

    @property
    def kind(self) -> str | None:
        """``f3d`` (one design) or ``f3z`` (a design with its linked designs)."""
        return None if self.archive is None else str(self.archive.kind)

    @property
    def status(self) -> str | None:
        """buildf3d's status of the assembly: ``complete``, ``partial``, ..."""
        return None if self.assembly is None else str(self.assembly.status)

    def _root_direction(self, name: str) -> tuple[float, float, float] | None:
        # buildf3d before 0.5 does not read the directions of the named views.
        if self.assembly is None:
            return None
        documents = list(self.assembly.documents)
        root_id = getattr(self.assembly, "root_document_id", None)
        if root_id is not None:
            documents = [item for item in documents if item.id == root_id]
        if len(documents) != 1:
            return None
        found = getattr(documents[0].design, name, None)
        if found is None or len(found) != 3:
            return None
        return (float(found[0]), float(found[1]), float(found[2]))

    @property
    def up_direction(self) -> tuple[float, float, float] | None:
        """Direction that points up in the named views of the root design."""
        return self._root_direction("up_direction")

    @property
    def front_direction(self) -> tuple[float, float, float] | None:
        """Direction in which the front view of the root design looks."""
        return self._root_direction("front_direction")

    @property
    def up_axis(self) -> Literal["z", "y"]:
        """``y`` for a design modelled Y up, as Fusion sets one up; else ``z``.

        A design modelled Y up has its top at +Y and its front view looking
        along -Z. Any other pair of directions, and a design whose directions
        were not read, counts as Z up, the convention of the package.
        """
        if self.up_direction == Y_UP[0] and self.front_direction == Y_UP[1]:
            return "y"
        return "z"

    @property
    def issues(self) -> list[tuple[str, str, str]]:
        """Severity, code and message of what buildf3d reports for the design."""
        if self.assembly is None:
            return []
        used = {item.document_id for item in self.assembly.instances}
        found = [
            (str(item.severity), str(item.code), _short(item.message))
            for item in self.assembly.issues
        ]
        for document in self.assembly.documents:
            if document.id in used:
                found.extend(
                    (str(item.severity), str(item.code), _short(item.message))
                    for item in document.design.issues
                )
        return found


def _thumbnail(kit: Any, archive: Any) -> PreviewImage | None:
    try:
        data = archive.get_preview(strict=False)
    except (kit.FusionError, KeyError, OSError):
        return None
    if not data or len(data) < 24 or not data.startswith(_PNG_SIGNATURE):
        return None
    width, height = struct.unpack_from(">II", data, 16)
    if not width or not height or width * height > _MAX_PREVIEW_PIXELS:
        return None
    return PreviewImage("image/png", "png", bytes(data), int(width), int(height))


def _stored_faces(model: Any, body: Any) -> list[Any] | None:
    """The faces of a body as its lumps and shells list them.

    ``None`` when a shell keeps faces in subshells, which this does not walk,
    or when a record of the chain is not decoded.
    """
    from cq_acis import FaceEntity, LumpEntity, ShellEntity

    def chain(first: Any, kind: type, follow: str) -> list[Any] | None:
        found: list[Any] = []
        seen: set[int] = set()
        reference = first
        while not reference.is_null and reference.index not in seen:
            seen.add(reference.index)
            try:
                entity = model.entities[reference.index]
            except IndexError:
                return None
            if not isinstance(entity, kind):
                return None
            found.append(entity)
            reference = getattr(entity, follow)
        return found

    faces: list[Any] = []
    lumps = chain(body.lump, LumpEntity, "next_lump")
    if lumps is None:
        return None
    for lump in lumps:
        shells = chain(lump.shell, ShellEntity, "next_shell")
        if shells is None:
            return None
        for shell in shells:
            if not shell.subshell.is_null:
                return None
            found = chain(shell.face, FaceEntity, "next_face")
            if found is None:
                return None
            faces.extend(found)
    return faces


def _face_positions(shape: Any, source: Any) -> dict[int, int]:
    """Map the faces of a compound of faces to their stored faces, by order."""
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopTools import TopTools_IndexedMapOfShape

    indexed = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, indexed)
    positions: dict[int, int] = {}
    explorer = TopExp_Explorer(shape, TopAbs_FACE)
    order = 0
    while explorer.More() and order < len(source):
        position = indexed.FindIndex(explorer.Current())
        if position and position not in positions:
            positions[position] = int(source[order])
        order += 1
        explorer.Next()
    return positions


def _measure(record: BodyRecord, shape: Any) -> None:
    box = shape.BoundingBox()
    record.shape = shape.wrapped
    record.face_count = len(shape.Faces())
    record.area_mm2 = float(shape.Area())
    record.bounds = (
        (float(box.xmin), float(box.ymin), float(box.zmin)),
        (float(box.xmax), float(box.ymax), float(box.zmax)),
    )


def _face_keys(record: BodyRecord, model: Any, positions: dict[int, int]) -> None:
    """Keep the appearance key of the faces of a shape that carry one.

    ``positions`` maps the ``TopExp.MapShapes`` index of a face to the entity
    index of its stored face.
    """
    if not record.face_palette:
        return
    for position, face_index in positions.items():
        key = _face_appearance_key(model, face_index)
        if key is not None:
            record.face_keys[int(position)] = key


def _fail(record: BodyRecord, exc: BaseException) -> None:
    """Keep why a body has no shape."""
    code = str(getattr(exc, "code", "") or "geometry.conversion_failed")
    record.shape = None
    record.status = "unsupported" if code.endswith("unsupported") else "failed"
    record.code = code
    record.reason = _short(exc)


def _convert_solid(record: BodyRecord, model: Any, entity: Any) -> bool:
    """Convert one body as a solid; return whether its faces are still to try.

    The body is done when it is converted or has no shape for good. A surface
    body of the design is done too: its faces are built here. A body that did
    not close keeps the outcome of the attempt (``solid_code``, ``reason``)
    for :func:`_convert_faces`; the error itself is not kept, because it
    holds on to the converter and the shapes of the attempt.
    """
    from cq_acis import BodyEntity, CadQueryConversionError, CadQueryConverter

    try:
        if not isinstance(entity, BodyEntity):
            raise CadQueryConversionError(
                "the ASM body has not been decoded", code="geometry.body_unsupported"
            )
        faces = _stored_faces(model, entity)
        record.stored_faces = 0 if faces is None else len(faces)
        # A surface body of the design stores its faces as two-sided.
        if faces and all(bool(face.double_sided) for face in faces):
            _convert_faces(record, model, entity)
            return False
        # One converter per body keeps a failed attempt from leaking OCCT
        # caches into another body's result.
        converter = CadQueryConverter(model, backend="occt")
        try:
            shape = converter.convert_body(entity)
            volume = float(shape.Volume())
            if (
                not shape.isValid()
                or not shape.Solids()
                or not math.isfinite(volume)
                or volume <= 0.0
            ):
                raise CadQueryConversionError(
                    "invalid or non-positive solid", code="geometry.body_invalid"
                )
        except CadQueryConversionError as exc:
            _fail(record, exc)
            record.solid_code = record.code
            # A cq-acis that only builds solids has nothing more to try.
            return hasattr(converter, "convert_body_faces")
        _measure(record, shape)
        record.status = "converted"
        record.code = None
        record.reason = None
        record.volume_mm3 = volume
        record.approximations = tuple(
            dict(item) for item in getattr(converter, "approximations", ())
        )
        source_faces = getattr(converter, "source_faces", None)
        if source_faces is not None:
            _face_keys(record, model, dict(source_faces(shape)))
    except ImportError:
        raise
    except CadQueryConversionError as exc:
        _fail(record, exc)
    except Exception as exc:  # noqa: BLE001 - an OCCT failure is reported per body
        _fail(record, RuntimeError(f"{type(exc).__name__}: {exc}"))
    return False


def _convert_faces(record: BodyRecord, model: Any, entity: Any) -> None:
    """Show a body by its faces: a surface body, or one that did not close.

    A body that did not close carries the outcome of the attempt to convert
    it as a solid (``solid_code``); a surface body of the design has none. The
    faces are built afresh, so a face the failed attempt left half repaired is
    not reused. A body of which no face can be built keeps the outcome of that
    attempt.
    """
    from cq_acis import CadQueryConversionError, CadQueryConverter

    first_code, first_reason = record.solid_code, record.reason
    try:
        converter = CadQueryConverter(model, backend="occt")
        try:
            result = converter.convert_body_faces(entity)
        except CadQueryConversionError as exc:
            if first_code is None:
                _fail(record, exc)
            return
        shape = result.shape
        _measure(record, shape)
        record.missing_faces = len(result.failures)
        record.missing_reasons = dict(
            Counter(
                str(getattr(error, "code", "") or "geometry.face_failed")
                for _, error in result.failures
            )
        )
        if record.stored_faces < record.face_count + record.missing_faces:
            record.stored_faces = record.face_count + record.missing_faces
        if first_code is None or (not result.failures and first_code in _SHEET_CODES):
            record.status = "sheet"
        else:
            record.status = "faces"
        if first_code is not None:
            record.code = first_code
            record.reason = first_reason
        elif result.failures:
            _, error = result.failures[0]
            record.code = str(getattr(error, "code", "") or "geometry.face_failed")
            record.reason = _short(error)
        else:
            record.code = None
            record.reason = None
        record.approximations = tuple(
            dict(item) for item in getattr(converter, "approximations", ())
        )
        _face_keys(record, model, _face_positions(shape.wrapped, result.faces))
    except ImportError:
        raise
    except Exception as exc:  # noqa: BLE001 - an OCCT failure is reported per body
        _fail(record, RuntimeError(f"{type(exc).__name__}: {exc}"))


def _shown_bodies(assembly: Any) -> dict[BodyKey, BodyRecord]:
    """The bodies of shown occurrences, in the order the assembly first uses them."""
    infos = {
        (document.id, body.id): body
        for document in assembly.documents
        for body in document.design.bodies
    }
    records: dict[BodyKey, BodyRecord] = {}
    for use in assembly.body_uses:
        key = (use.document_id, use.body_id)
        if not use.visible or key in records:
            continue
        info = infos.get(key)
        mapped = (
            info is not None
            and info.blob_member is not None
            and info.blob_key is not None
        )
        records[key] = BodyRecord(
            index=len(records),
            document_id=key[0],
            body_id=key[1],
            name=None if info is None else info.name,
            blob_member=None if info is None else info.blob_member,
            blob_key=None if info is None else info.blob_key,
            code="fusion.not_converted" if mapped else "fusion.body_unmapped",
            reason=(
                "the body was not converted"
                if mapped
                else "the design names no ASM body for it"
            ),
            material_name=getattr(info, "material_name", None),
            face_palette={
                str(face_key).lower(): colour
                for face_key, value in (
                    getattr(info, "face_colors", None) or {}
                ).items()
                if (colour := linear_colour(value)) is not None
            },
        )
    return records


def _blob_bodies(model: Any) -> Any:
    """How a blob finds the body of a key: by entity ID, else by position."""
    from cq_acis import BodyEntity, RawEntity

    stored = [
        entity
        for entity in model.entities
        if isinstance(entity, BodyEntity)
        or (isinstance(entity, RawEntity) and entity.type_name == "body")
    ]
    # A blob that does not number its entities is addressed by position.
    positional = all(entity.entity_id in (None, -1) for entity in stored)
    numbered: dict[Any, Any] = {}
    for entity in stored:
        numbered.setdefault(entity.entity_id, entity)

    def find(key: int) -> Any | None:
        if positional:
            return stored[key] if 0 <= key < len(stored) else None
        return numbered.get(key)

    return find


def _convert(
    archive: Any, assembly: Any, *, faces_seconds: float | None = None
) -> dict[BodyKey, BodyRecord]:
    """Convert every shown body once. Raises ``ImportError`` without a kernel.

    Every body is first converted as a solid. The bodies that did not close
    are then shown by their faces, the ones with the fewest faces first, while
    ``faces_seconds`` since the start allow it (see :func:`read_source`).
    """
    from cq_acis import parse_sab_model

    started = time.perf_counter()
    records = _shown_bodies(assembly)
    by_blob: dict[tuple[str, str], list[BodyRecord]] = {}
    for record in records.values():
        if record.blob_member is not None and record.blob_key is not None:
            by_blob.setdefault((record.document_id, record.blob_member), []).append(
                record
            )
    package = str(archive.kind) == "f3z"
    owners: dict[str, Any] = {}

    def load(document_id: str, member: str) -> Any:
        owner = owners.get(document_id)
        if owner is None:
            owner = (
                archive.open_document(document_id, strict=False) if package else archive
            )
            owners[document_id] = owner
        model = parse_sab_model(owner.read_member(member), source_id=member)
        # The ASM header does not give the unit; a Fusion design is in centimetres.
        return dataclasses.replace(
            model,
            metadata=dataclasses.replace(model.metadata, units_mm=SOURCE_TO_TARGET),
        )

    # What a face has cost so far, to tell whether the faces of a body that
    # did not close can be built in the time that is left.
    spent_seconds = 0.0
    spent_faces = 0
    pending: dict[tuple[str, str], list[BodyRecord]] = {}
    for (document_id, member), wanted in by_blob.items():
        try:
            model = load(document_id, member)
        except ImportError:
            raise
        except Exception as exc:  # noqa: BLE001 - the blob fails for all its bodies
            for record in wanted:
                record.status = "failed"
                record.code = "fusion.blob_unreadable"
                record.reason = _short(f"{type(exc).__name__}: {exc}")
            continue
        find = _blob_bodies(model)
        for record in wanted:
            entity = find(int(record.blob_key))  # type: ignore[arg-type]
            if entity is None:
                record.code = "fusion.body_key_missing"
                record.reason = f"the ASM blob holds no body for key {record.blob_key}"
                continue
            began = time.perf_counter()
            if _convert_solid(record, model, entity):
                pending.setdefault((document_id, member), []).append(record)
            elif record.shape is not None:
                spent_seconds += time.perf_counter() - began
                spent_faces += max(record.stored_faces, record.face_count, 1)

    # The blobs with the fewest faces to build come first, so that one heavy
    # body does not take the time of many light ones.
    out_of_time = False
    for key in sorted(
        pending, key=lambda item: sum(max(r.stored_faces, 1) for r in pending[item])
    ):
        waiting = sorted(pending[key], key=lambda item: (item.stored_faces, item.index))
        find = None
        for record in waiting:
            reason = None
            if faces_seconds is not None:
                left = faces_seconds - (time.perf_counter() - started)
                if out_of_time or left <= 0.0:
                    out_of_time = True
                    reason = "not started within the time allowed"
                elif spent_faces >= _ESTIMATE_MIN_FACES:
                    expected = (
                        _ESTIMATE_MARGIN
                        * spent_seconds
                        / spent_faces
                        * max(record.stored_faces, 1)
                    )
                    if expected > left:
                        reason = "not expected to end within the time allowed"
            if reason is not None:
                record.status = "skipped"
                record.code = "fusion.time_limit"
                record.reason = (
                    f"the body did not close into a solid; its faces were {reason}"
                )
                continue
            if find is None:
                try:
                    model = load(*key)
                except ImportError:
                    raise
                except Exception:  # noqa: BLE001 - the bodies keep the first outcome
                    break
                find = _blob_bodies(model)
            entity = find(int(record.blob_key))  # type: ignore[arg-type]
            if entity is None:
                continue
            began = time.perf_counter()
            _convert_faces(record, model, entity)
            if record.shape is not None:
                spent_seconds += time.perf_counter() - began
                spent_faces += max(record.stored_faces, record.face_count, 1)
    return records


def read_source(
    path: Path | str,
    *,
    limits: Any | None = None,
    convert: bool = True,
    faces_seconds: float | None = None,
) -> FusionSource:
    """Read one Fusion archive and (optionally) convert its shown bodies to OCCT.

    ``limits`` is a ``buildf3d.Limits`` that tightens the reader's ceilings. A
    file buildf3d cannot read and a missing geometry kernel are kept on the
    result (``read_error``, ``kernel_missing``); only a path that is not a ZIP
    archive raises.

    ``faces_seconds`` bounds the extra work for bodies that do not close into
    a solid. Their faces are built after every body has been tried as a
    solid. Counting from the start of the conversion, the faces of a body are
    not started once that many seconds have passed, nor when they are not
    expected to be built within them, judging by twice the time the faces
    converted so far have taken per face (once a hundred faces have been
    converted); the body is then reported as skipped. One body is never
    interrupted, and the solids are converted whatever the time. ``None``
    builds the faces of every such body.
    """
    if faces_seconds is not None and not (
        math.isfinite(faces_seconds) and faces_seconds > 0.0
    ):
        raise ValueError("faces_seconds must be a positive finite number")
    source_path = Path(path)
    if not source_path.is_file():
        raise FusionReadError(f"Fusion source is not a file: {source_path}")
    kit = _kit()
    digest, byte_length = hash_file(source_path)
    with source_path.open("rb") as stream:
        head = stream.read(len(SIGNATURE))
    if not is_zip_archive(head):
        raise FusionReadError(f"not a Fusion archive (no ZIP header): {source_path}")

    archive: Any | None = None
    assembly: Any | None = None
    read_error: Failure | None = None
    started = time.perf_counter()
    try:
        if limits is None:
            archive = kit.readfile(source_path, strict=False)
        else:
            archive = kit.readfile(source_path, limits=limits, strict=False)
        assembly = archive.read_assembly(strict=False)
    except (kit.FusionError, KeyError, OSError, ValueError, OverflowError) as exc:
        read_error = _failure(exc, "fusion.unreadable")
    read_seconds = time.perf_counter() - started
    thumbnail = None if archive is None else _thumbnail(kit, archive)

    bodies: dict[BodyKey, BodyRecord] = {}
    canvases: dict[CanvasKey, CanvasRecord] = {}
    kernel_missing = False
    convert_seconds = 0.0
    if assembly is not None:
        try:
            canvases = _canvases(archive, assembly)
        except (kit.FusionError, AttributeError, KeyError, OSError, ValueError):
            # Pictures are an extra of the visualization; the design is read
            # without them.
            canvases = {}
        started = time.perf_counter()
        if convert:
            try:
                bodies = _convert(archive, assembly, faces_seconds=faces_seconds)
            except ImportError:
                kernel_missing = True
                bodies = _shown_bodies(assembly)
        else:
            bodies = _shown_bodies(assembly)
        convert_seconds = time.perf_counter() - started
    return FusionSource(
        path=source_path,
        digest=digest,
        byte_length=byte_length,
        archive=archive,
        assembly=assembly,
        read_error=read_error,
        bodies=bodies,
        kernel_missing=kernel_missing,
        thumbnail=thumbnail,
        read_seconds=read_seconds,
        convert_seconds=convert_seconds,
        canvases=canvases,
    )


def _canvases(archive: Any, assembly: Any) -> dict[CanvasKey, CanvasRecord]:
    """The canvases that a shown component places, with their images."""
    # buildf3d before 0.4 does not read canvases.
    uses = getattr(assembly, "canvas_uses", None) or []
    wanted = {(use.document_id, use.canvas_id) for use in uses if use.visible}
    if not wanted:
        return {}
    package = str(archive.kind) == "f3z"
    owners: dict[str, Any] = {}
    records: dict[CanvasKey, CanvasRecord] = {}
    total = 0
    for document in assembly.documents:
        for canvas in document.design.canvases:
            key = (document.id, canvas.id)
            if key not in wanted:
                continue
            origin, u_axis, v_axis = canvas.origin, canvas.u_axis, canvas.v_axis
            corners = tuple(
                tuple(
                    SOURCE_TO_TARGET * (origin[i] + s * u_axis[i] + t * v_axis[i])
                    for i in range(3)
                )
                for s, t in canvas.corners
            )
            record = CanvasRecord(
                document_id=document.id,
                canvas_id=canvas.id,
                name=canvas.name,
                corners=corners,  # type: ignore[arg-type]
                opacity=float(canvas.opacity),
                image_name=canvas.image,
            )
            records[key] = record
            if canvas.image_member is None:
                record.reason = "the design does not hold the image file"
                continue
            try:
                owner = owners.get(document.id)
                if owner is None:
                    owner = (
                        archive.open_document(document.id, strict=False)
                        if package
                        else archive
                    )
                    owners[document.id] = owner
                data = owner.read_member(canvas.image_member)
            except Exception as exc:  # noqa: BLE001 - one image fails, the design stays
                record.reason = _short(f"{type(exc).__name__}: {exc}")
                continue
            info = image_info(data)
            problem = image_problem(data, info)
            if problem is None and total + len(data) > MAX_PICTURE_BYTES:
                problem = (
                    "the images of the design are larger than "
                    f"{MAX_PICTURE_BYTES // (1024 * 1024)} MB together"
                )
            if problem is not None:
                record.reason = problem
                continue
            total += len(data)
            record.image, record.info = data, info
    return records


# -- classification -----------------------------------------------------------------


@dataclass(slots=True)
class Classification:
    """What each shown body contributes."""

    bodies: list[BodyRecord] = field(default_factory=list)
    unsupported_reasons: Counter[str] = field(default_factory=Counter)

    @property
    def converted(self) -> list[BodyRecord]:
        return [body for body in self.bodies if body.shape is not None]

    def with_status(self, status: str) -> list[BodyRecord]:
        return [body for body in self.bodies if body.status == status]


def classify(source: FusionSource) -> Classification:
    """Every shown body with its converted shape or the reason it has none."""
    result = Classification(bodies=list(source.bodies.values()))
    for body in result.bodies:
        if body.status in {"unsupported", "failed"} and body.reason_key:
            result.unsupported_reasons[body.reason_key] += 1
    return result


# -- placement ----------------------------------------------------------------------


def transform_matrix(values: Any, *, scale: float = SOURCE_TO_TARGET) -> Matrix4:
    """A row-major buildf3d transform (centimetres) as a matrix in millimetres."""
    m = [float(value) for value in values]
    return (
        (m[0], m[1], m[2], m[3] * scale),
        (m[4], m[5], m[6], m[7] * scale),
        (m[8], m[9], m[10], m[11] * scale),
        (0.0, 0.0, 0.0, 1.0),
    )


def inverse_rigid(matrix: Matrix4) -> Matrix4:
    """The inverse of a rigid placement: the transposed rotation and its shift."""
    rows = [tuple(float(value) for value in row[:3]) for row in matrix[:3]]
    shift = [float(row[3]) for row in matrix[:3]]
    turned = [tuple(rows[j][i] for j in range(3)) for i in range(3)]
    back = [-sum(turned[i][k] * shift[k] for k in range(3)) for i in range(3)]
    return (
        (*turned[0], back[0]),
        (*turned[1], back[1]),
        (*turned[2], back[2]),
        (0.0, 0.0, 0.0, 1.0),
    )


@dataclass(slots=True)
class Instance:
    """One placed component of the assembly (millimetres).

    ``shown`` is false under a hidden occurrence path; ``hidden_here`` marks
    the occurrence that is hidden while its parent is shown. ``local`` places
    the instance in its parent, ``world`` in the root design.
    """

    index: int
    parent: int | None
    document_id: str
    component_id: int
    component_name: str | None
    occurrence_document_id: str | None
    occurrence_id: int | None
    name: str
    placement: str
    world: Matrix4
    local: Matrix4
    shown: bool
    hidden_here: bool
    children: list[int] = field(default_factory=list)
    bodies: list[BodyKey] = field(default_factory=list)
    #: Linear colour of each entry of ``bodies`` at this place, or ``None``.
    colours: list[Rgba | None] = field(default_factory=list)
    hidden_bodies: int = 0
    #: Canvases of the component, when the instance is shown.
    canvases: list[CanvasKey] = field(default_factory=list)


def instances(source: FusionSource) -> list[Instance]:
    """The placed components in depth-first order, parents first."""
    assembly = source.assembly
    if assembly is None:
        return []
    result: list[Instance] = []
    for index, item in enumerate(assembly.instances):
        parent = item.parent
        world = transform_matrix(item.transform)
        above = None if parent is None else result[parent]
        shown = bool(item.visible)
        node = Instance(
            index=index,
            parent=parent,
            document_id=item.document_id,
            component_id=item.component_id,
            component_name=item.component_name,
            occurrence_document_id=item.occurrence_document_id,
            occurrence_id=item.occurrence_id,
            name=item.name,
            placement=item.placement,
            world=world,
            local=(
                world if above is None else matmul(inverse_rigid(above.world), world)
            ),
            shown=shown,
            hidden_here=not shown and (above is None or above.shown),
        )
        result.append(node)
        if above is not None:
            above.children.append(index)
    for use in assembly.body_uses:
        node = result[use.instance]
        if use.visible:
            node.bodies.append((use.document_id, use.body_id))
            node.colours.append(linear_colour(getattr(use, "color", None)))
        elif node.shown:
            node.hidden_bodies += 1
    for use in getattr(assembly, "canvas_uses", None) or []:
        if use.visible:
            result[use.instance].canvases.append((use.document_id, use.canvas_id))
    return result


@dataclass(frozen=True, slots=True)
class Placement:
    """One converted body placed in the frame of the root design (millimetres)."""

    body: BodyRecord
    matrix: Matrix4
    label: str
    #: Linear colour of the body at this place, or ``None``.
    colour: Rgba | None = None


def placements(source: FusionSource) -> list[Placement]:
    """Every converted body at each place a shown occurrence puts it."""
    result: list[Placement] = []
    for node in instances(source):
        if not node.shown:
            continue
        for key, colour in zip(node.bodies, node.colours, strict=True):
            body = source.bodies.get(key)
            if body is not None and body.shape is not None:
                result.append(Placement(body, node.world, body.label, colour))
    return result


# -- mapping --------------------------------------------------------------------------


def _diagnostic(
    code: str,
    severity: str,
    action: str,
    message: str,
    source_id: str,
    details: dict[str, Any] | None = None,
) -> ImportDiagnostic:
    return ImportDiagnostic(
        code=code,
        severity=severity,  # type: ignore[arg-type]
        action=action,  # type: ignore[arg-type]
        message=message,
        source_document_id=source_id,
        details=details,
    )


class FusionImporter:
    """Importer for Autodesk Fusion designs (``.f3d``, ``.f3z``).

    ``limits`` is a ``buildf3d.Limits`` that tightens the reader's ceilings.
    ``faces_seconds`` bounds the time in which the faces of bodies that do not
    close into a solid are built (see :func:`read_source`). The adapter needs
    ``buildf3d`` and ``cq-acis[occt]``, which the distribution requires on
    Python 3.11 and later.
    """

    format_name = "f3d"
    suffixes = frozenset({".f3d", ".f3z"})

    def __init__(
        self, *, limits: Any | None = None, faces_seconds: float | None = None
    ) -> None:
        self.limits = limits
        self.faces_seconds = faces_seconds

    @property
    def accepted_suffixes(self) -> frozenset[str]:
        return self.suffixes

    def probe(self, path: Path) -> float:
        """Return a bounded confidence from the ZIP header and the suffix.

        Many formats are ZIP archives, so a file without a Fusion suffix gets
        a low confidence.
        """
        source_path = Path(path)
        try:
            if not source_path.is_file():
                return 0.0
            with source_path.open("rb") as stream:
                head = stream.read(len(SIGNATURE))
        except OSError:
            return 0.0
        if not is_zip_archive(head):
            return 0.0
        return 0.9 if source_path.suffix.lower() in self.suffixes else 0.1

    def import_file(
        self,
        path: Path,
        *,
        options: ImportOptions,
        resources: ResourceWriter,
    ) -> ImportResult:
        """Map one Fusion design to a package with its shown bodies."""
        if options.ir_version != CURRENT_IR_VERSION:
            raise UnsupportedIRVersionError(
                f"{ADAPTER_NAME} supports IR {CURRENT_IR_VERSION}, "
                f"not {options.ir_version}"
            )
        source = read_source(path, limits=self.limits, faces_seconds=self.faces_seconds)
        return map_source(source, options=options, resources=resources)


def _signature(matrix: Matrix4) -> tuple[float, ...]:
    return tuple(round(float(value), 9) + 0.0 for row in matrix[:3] for value in row)


def map_source(
    source: FusionSource,
    *,
    options: ImportOptions,
    resources: ResourceWriter,
) -> ImportResult:
    """Map an already read :class:`FusionSource` to an :class:`ImportResult`."""
    key = source.digest[:12]
    stem = source.path.stem or "model"
    name_slug = slug(stem)
    source_format = source.kind or source.path.suffix.lower().lstrip(".") or "f3d"
    if source_format not in SOURCE_FORMATS:
        source_format = "f3d"
    source_id = f"source-{source_format}-{key}"
    source_ref = SourceRef(document_id=source_id, source_kind="fusion-archive")
    diagnostics: list[ImportDiagnostic] = []
    assembly = source.assembly
    classification = classify(source)
    # Every body with a shape: the solids, and the bodies shown by their faces.
    converted = classification.converted
    solids = [body for body in converted if body.solid]
    sheets = classification.with_status("sheet")
    faces_only = classification.with_status("faces")
    incomplete = [body for body in converted if body.missing_faces]
    missing_faces = sum(body.missing_faces for body in incomplete)
    skipped_canvases = [c for c in source.canvases.values() if c.reason is not None]
    unsupported = classification.with_status("unsupported")
    failed = classification.with_status("failed")
    skipped = classification.with_status("skipped")
    missing = classification.with_status("missing")
    thumbnail = source.thumbnail
    tree = instances(source)
    shown = [node for node in tree if node.shown]
    issues = source.issues
    issue_codes = Counter(code for _severity, code, _message in issues)

    # Read state ------------------------------------------------------------------
    blocked = True
    if source.read_error is not None:
        failure = source.read_error
        diagnostics.append(
            _diagnostic(
                "FUSION_LIMIT" if failure.limit else "FUSION_READ_FAILED",
                "error",
                "unresolved",
                (
                    f"buildf3d stopped at a resource limit: {failure.message}"
                    if failure.limit
                    else f"buildf3d could not read the archive: {failure.message}"
                ),
                source_id,
                failure.as_dict(),
            )
        )
    elif not tree:
        diagnostics.append(
            _diagnostic(
                "FUSION_DESIGN_UNSUPPORTED",
                "error",
                "unresolved",
                (
                    "The component tree of the design could not be read"
                    + (f": {issues[0][2]}" if issues else ".")
                ),
                source_id,
                {
                    "status": source.status,
                    "issues": dict(issue_codes.most_common(12)),
                },
            )
        )
    elif source.kernel_missing:
        diagnostics.append(
            _diagnostic(
                "FUSION_KERNEL_MISSING",
                "error",
                "unresolved",
                (
                    "The geometry kernel is not installed (cq-acis's occt extra); "
                    "the bodies cannot be converted."
                ),
                source_id,
            )
        )
    else:
        blocked = False
    if tree and source.status not in {None, "complete"}:
        diagnostics.append(
            _diagnostic(
                "FUSION_DESIGN_PARTIAL",
                "warning",
                "skipped",
                (
                    "Part of the design is stored in a layout buildf3d does not "
                    f"read ({len(issues)} notes); the rest is converted."
                ),
                source_id,
                {
                    "status": source.status,
                    "issues": dict(issue_codes.most_common(12)),
                    "messages": [message for _s, _c, message in issues[:8]],
                },
            )
        )

    # Identifiers -----------------------------------------------------------------
    documents = [] if assembly is None else list(assembly.documents)
    document_number = {document.id: n for n, document in enumerate(documents)}
    package_file = source_format == "f3z"
    document_source = {
        document.id: (
            f"source-f3d-{document_number[document.id]}-{key}"
            if package_file
            else source_id
        )
        for document in documents
    }

    def product_of(document_id: str, component_id: int) -> str:
        return f"product-{document_number[document_id]}-{component_id}-{key}"

    ir_body_id = {
        (body.document_id, body.body_id): (
            f"body-{document_number[body.document_id]}-{body.body_id}-{key}"
        )
        for body in converted
    }

    # Geometry ------------------------------------------------------------------------
    world_bounds: Bounds | None = None
    for node in shown:
        for body_key in node.bodies:
            body = source.bodies.get(body_key)
            if body is not None and body.bounds is not None:
                world_bounds = merge_bounds(
                    world_bounds, transform_bounds(body.bounds, node.world)
                )
    linear_deflection = max(
        diagonal(world_bounds) * options.mesh_linear_deflection_ratio, 1e-6
    )
    # One mesh per body and colour: an appearance applied to an occurrence can
    # colour one placement of a body differently from another.
    shapes_by_key: dict[str, Any] = {}
    body_colours: dict[str, Rgba] = {}
    face_colours: dict[str, dict[int, Rgba]] = {}
    mesh_key_of: dict[tuple[BodyKey, Rgba | None], str] = {}
    body_of_mesh: dict[str, str] = {}
    variants: Counter[BodyKey] = Counter()

    def mesh_key(body_key: BodyKey, colour: Rgba | None) -> str:
        known = mesh_key_of.get((body_key, colour))
        if known is not None:
            return known
        body = source.bodies[body_key]
        number = variants[body_key]
        variants[body_key] += 1
        key_ = body.key if number == 0 else f"{body.key}-{number}"
        mesh_key_of[(body_key, colour)] = key_
        body_of_mesh[key_] = body.key
        shapes_by_key[key_] = body.shape
        if colour is not None:
            body_colours[key_] = colour
        painted = {
            index: face_colour
            for index, face_colour in body.face_colours.items()
            if face_colour != colour
        }
        if painted:
            face_colours[key_] = painted
        return key_

    # Configurations: instances of one component share a configuration when
    # their children sit at the same places with the same visibility. A path
    # pose can place the children of two instances differently; those
    # instances get a configuration each.
    configuration_of: dict[int, str] = {}
    occurrence_of: dict[int, str] = {}
    configurations: list[Configuration] = []
    occurrences: list[Occurrence] = []
    known: dict[tuple[Any, ...], str] = {}
    members: dict[str, list[str]] = {}
    hidden_configuration: dict[str, str] = {}
    first_configuration: dict[str, str] = {}

    def body_ids_of(node: Instance) -> list[str]:
        return [ir_body_id[item] for item in node.bodies if item in ir_body_id]

    def hidden_stub(node: Instance) -> str:
        product_id = product_of(node.document_id, node.component_id)
        stub = hidden_configuration.get(product_id)
        if stub is None:
            stub = f"configuration-hidden-{len(hidden_configuration)}-{key}"
            hidden_configuration[product_id] = stub
            configurations.append(
                Configuration(
                    id=stub,
                    name="Hidden",
                    product_id=product_id,
                    body_ids=[],
                    occurrence_ids=[],
                    source=SourceRef(
                        document_id=document_source[node.document_id],
                        source_kind="fusion-component",
                        source_id=str(node.component_id),
                    ),
                )
            )
        return stub

    for node in reversed(tree):
        if not node.shown:
            if node.hidden_here:
                configuration_of[node.index] = hidden_stub(node)
            continue
        product_id = product_of(node.document_id, node.component_id)
        children = [tree[index] for index in node.children]
        signature = (
            product_id,
            tuple(body_ids_of(node)),
            tuple(
                (
                    child.occurrence_document_id,
                    child.occurrence_id,
                    _signature(child.local),
                    child.hidden_here,
                    configuration_of[child.index],
                )
                for child in children
            ),
        )
        configuration_id = known.get(signature)
        if configuration_id is None:
            configuration_id = f"configuration-{len(known)}-{key}"
            known[signature] = configuration_id
            ids: list[str] = []
            for child in children:
                occurrence_id = f"occurrence-{len(occurrences)}-{key}"
                ids.append(occurrence_id)
                occurrences.append(
                    Occurrence(
                        id=occurrence_id,
                        name=child.name.strip() or None,
                        product_id=product_of(child.document_id, child.component_id),
                        configuration_id=configuration_of[child.index],
                        transform=Transform(matrix=child.local),  # type: ignore[arg-type]
                        visible=False if child.hidden_here else None,
                        source=SourceRef(
                            document_id=document_source[
                                child.occurrence_document_id or child.document_id
                            ],
                            source_kind="fusion-occurrence",
                            source_id=str(child.occurrence_id),
                            metadata={"placement": child.placement},
                        ),
                    )
                )
            members[configuration_id] = ids
            configurations.append(
                Configuration(
                    id=configuration_id,
                    name="Current",
                    product_id=product_id,
                    body_ids=body_ids_of(node),
                    occurrence_ids=ids,
                    source=SourceRef(
                        document_id=document_source[node.document_id],
                        source_kind="fusion-component",
                        source_id=str(node.component_id),
                    ),
                )
            )
        configuration_of[node.index] = configuration_id
        first_configuration[product_id] = configuration_id
        for child, occurrence_id in zip(
            children, members[configuration_id], strict=True
        ):
            occurrence_of[child.index] = occurrence_id

    # glTF nodes: one per shown occurrence, then one per body of its component.
    glb_nodes: list[GlbNode] = []
    node_of: dict[int, int] = {}
    for node in shown:
        product_id = product_of(node.document_id, node.component_id)
        parent = None if node.parent is None else node_of.get(node.parent)
        own: int | None = None
        if node.parent is not None:
            own = len(glb_nodes)
            glb_nodes.append(
                GlbNode(
                    name=node.name.strip()
                    or (node.component_name or "").strip()
                    or f"component {node.component_id}",
                    parent=parent,
                    matrix=node.local,
                    key=None,
                    extras={"id": occurrence_of[node.index], "product": product_id},
                )
            )
            node_of[node.index] = own
        for body_key, colour in zip(node.bodies, node.colours, strict=True):
            body = source.bodies.get(body_key)
            if body is None or body_key not in ir_body_id:
                continue
            glb_nodes.append(
                GlbNode(
                    name=body.label,
                    parent=own,
                    matrix=IDENTITY,
                    key=mesh_key(body_key, colour),
                    extras={
                        "id": ir_body_id[body_key],
                        "product": product_id,
                        "body": ir_body_id[body_key],
                    },
                )
            )

    body_placements = sum(
        1 for node in shown for item in node.bodies if item in ir_body_id
    )
    coloured_placements = sum(
        1
        for node in shown
        for item, colour in zip(node.bodies, node.colours, strict=True)
        if item in ir_body_id and colour is not None
    )
    coloured_faces = sum(len(body.face_colours) for body in converted)
    bodies_with_face_colours = sum(bool(body.face_colours) for body in converted)

    root = tree[0] if tree else None
    root_name = stem
    if root is not None:
        named = (root.component_name or "").strip()
        if named.casefold() not in _PLACEHOLDER_NAMES:
            root_name = named
    root_product_id = (
        f"product-{name_slug}-{key}"
        if root is None
        else product_of(root.document_id, root.component_id)
    )
    root_configuration_id = (
        f"configuration-{name_slug}-{key}"
        if root is None
        else configuration_of[root.index]
    )

    resource_records: list[Any] = []
    representations: list[GeometryRepresentation] = []
    visualizations: list[Visualization] = []
    representation_of_body: dict[BodyKey, str] = {}
    glb_result = None
    if converted and options.include_visualization_mesh:
        glb_result = build_glb(
            glb_nodes,
            shapes_by_key,
            linear_deflection=linear_deflection,
            angular_deflection=options.mesh_angular_deflection,
            include_edges=options.mesh_include_edges,
            generator=f"{ADAPTER_NAME} {ADAPTER_VERSION}",
            root_name=root_name,
            body_colours=body_colours,
            face_colours=face_colours,
            # A design modelled Y up is shown as Fusion shows it: its root is
            # not turned. The coordinates stay those of the design.
            up_axis=source.up_axis,
            root_extras={
                "cad3d_ir_fusion": {
                    "source_format": source_format,
                    "buildf3d_version": buildf3d_version(),
                    "cq_acis_version": cq_acis_version(),
                    "linear_deflection_mm": linear_deflection,
                    "angular_deflection_rad": options.mesh_angular_deflection,
                }
            },
        )
        if glb_result.failed_keys:
            # A body with several colours has several meshes; report it once.
            failed_meshes: dict[str, str] = {}
            for mesh, reason in glb_result.failed_keys.items():
                failed_meshes.setdefault(body_of_mesh.get(mesh, mesh), reason)
            diagnostics.append(
                _diagnostic(
                    "FUSION_MESH_FAILED",
                    "warning",
                    "skipped",
                    (
                        f"{len(failed_meshes)} converted bodies could not be "
                        "tessellated and are left out of the visualization."
                    ),
                    source_id,
                    {"bodies": dict(list(failed_meshes.items())[:20])},
                )
            )
        resource = resources.write_chunks(
            id=f"resource-{name_slug}-{key}",
            name=f"{stem} visualization mesh",
            uri=f"geometry/{name_slug}-{key}.glb",
            chunks=_iter_bytes(glb_result.payload),
            media_type=GLB_MEDIA_TYPE,
            encoding=GLB_ENCODING,
            source=source_ref,
            properties={
                "buildf3d_version": buildf3d_version(),
                "cq_acis_version": cq_acis_version(),
            },
        )
        resource_records.append(resource)
        placed = glb_result.placed_bounds or world_bounds
        visualizations.append(
            Visualization(
                id=f"visualization-{name_slug}-{key}",
                name=f"{stem} visualization",
                kind="glb",
                scope="package",
                resource_id=resource.id,
                units=UnitSystem(length_unit="mm"),
                bounds=None if placed is None else BBox3(min=placed[0], max=placed[1]),
                derivation=RepresentationDerivation(
                    relation="tessellated",
                    method=(
                        "Fusion ASM bodies to OCCT (cq-acis) through OCCT "
                        "BRepMesh_IncrementalMesh to glTF binary"
                    ),
                    tolerance=linear_deflection,
                    source=source_ref,
                    metadata={
                        "include_edges": options.mesh_include_edges,
                        "angular_deflection_rad": options.mesh_angular_deflection,
                        "shared_meshes": len(shapes_by_key),
                    },
                ),
                statistics={
                    "triangles": glb_result.triangle_count,
                    "line_segments": glb_result.line_segment_count,
                    "placed_triangles": glb_result.placed_triangles,
                    "placed_line_segments": glb_result.placed_line_segments,
                    "vertices": glb_result.vertex_count,
                    "nodes": glb_result.node_count,
                    "meshes": glb_result.mesh_count,
                    "materials": glb_result.material_count,
                    "bodies": len(converted),
                },
                source=source_ref,
            )
        )
    # Canvases: the image files are resources of the package, and each place
    # a shown component puts one is listed in the metadata. The visualization
    # GLB stays geometry only; cad3d_ir_fusion.pictures adds them for display.
    picture_resource: dict[CanvasKey, str] = {}
    pictures: list[dict[str, Any]] = []
    if glb_result is not None:
        # An occurrence ID repeats under every use of its parent product, so a
        # place is the chain of occurrence IDs from the root design.
        chain_of: dict[int, list[str]] = {}
        for node in shown:
            chain = (
                []
                if node.parent is None
                else [*chain_of[node.parent], occurrence_of[node.index]]
            )
            chain_of[node.index] = chain
            for canvas_key in node.canvases:
                record = source.canvases.get(canvas_key)
                if record is None or record.image is None or record.info is None:
                    continue
                resource_id = picture_resource.get(canvas_key)
                if resource_id is None:
                    number = len(picture_resource)
                    suffix = "png" if record.info.media_type == "image/png" else "jpg"
                    picture_record = resources.write_chunks(
                        id=f"resource-picture-{number}-{key}",
                        name=f"{record.name.strip() or 'canvas'} image",
                        uri=f"pictures/{name_slug}-{number}-{key}.{suffix}",
                        chunks=_iter_bytes(record.image),
                        media_type=record.info.media_type,
                        encoding=suffix,
                        source=SourceRef(
                            document_id=source_id,
                            source_kind="fusion-canvas",
                            source_id=str(record.canvas_id),
                        ),
                        properties={
                            "role": "picture-image",
                            "width": record.info.width,
                            "height": record.info.height,
                            "alpha": record.info.alpha,
                        },
                    )
                    resource_records.append(picture_record)
                    resource_id = picture_record.id
                    picture_resource[canvas_key] = resource_id
                pictures.append(
                    {
                        "name": record.name.strip() or "canvas",
                        "resource_id": resource_id,
                        "occurrence_path": chain,
                        "corners": [list(corner) for corner in record.corners],
                        "opacity": record.opacity,
                    }
                )
    pictures_placed = len(pictures)
    if converted and options.include_brep:
        for position, body in enumerate(converted):
            body_key = (body.document_id, body.body_id)
            payload = brep_bytes(body.shape)
            brep_resource = resources.write_chunks(
                id=f"resource-brep-{position}-{key}",
                name=f"{body.label} B-Rep",
                uri=f"geometry/{name_slug}-{key}-{position}.brep",
                chunks=_iter_bytes(payload),
                media_type=BREP_MEDIA_TYPE,
                encoding=BREP_ENCODING,
                source=source_ref,
                properties={"cq_acis_version": cq_acis_version(), "frame": "component"},
            )
            resource_records.append(brep_resource)
            representation_id = f"representation-brep-{position}-{key}"
            representations.append(
                GeometryRepresentation(
                    id=representation_id,
                    name=f"{body.label} B-Rep",
                    kind="brep",
                    role="design",
                    fidelity="exact" if body.exact else "approximate",
                    resource_id=brep_resource.id,
                    units=UnitSystem(length_unit="mm"),
                    bounds=(
                        None
                        if body.bounds is None
                        else BBox3(min=body.bounds[0], max=body.bounds[1])
                    ),
                    derivation=RepresentationDerivation(
                        relation="converted",
                        method="Fusion ASM body (cq-acis) to OCCT BRepTools ASCII",
                        source=source_ref,
                        metadata={
                            "status": body.status,
                            "stored_fits": len(body.approximations),
                            "missing_faces": body.missing_faces,
                        },
                    ),
                    source=source_ref,
                )
            )
            representation_of_body[body_key] = representation_id

    # Package objects ---------------------------------------------------------------
    bodies: list[Body] = []
    for body in converted:
        body_key = (body.document_id, body.body_id)
        bodies.append(
            Body(
                id=ir_body_id[body_key],
                name=body.label,
                representation_ids=(
                    [representation_of_body[body_key]]
                    if body_key in representation_of_body
                    else []
                ),
                source=SourceRef(
                    document_id=document_source[body.document_id],
                    source_kind="fusion-body",
                    source_id=str(body.body_id),
                    metadata={"status": body.status},
                ),
                properties={
                    "fusion_body_id": body.body_id,
                    "status": body.status,
                    "faces": body.face_count,
                    "stored_faces": body.stored_faces,
                    "missing_faces": body.missing_faces,
                    "volume_mm3": body.volume_mm3,
                    "area_mm2": body.area_mm2,
                    "stored_fits": len(body.approximations),
                    **({"material": body.material_name} if body.material_name else {}),
                    **(
                        {"coloured_faces": len(body.face_colours)}
                        if body.face_colours
                        else {}
                    ),
                },
            )
        )
    product_definitions: list[ProductDefinition] = []
    seen_products: set[str] = set()
    components_of: dict[str, dict[int, Any]] = {}
    for node in tree:
        if not node.shown and not node.hidden_here:
            continue
        product_id = product_of(node.document_id, node.component_id)
        if product_id in seen_products:
            continue
        seen_products.add(product_id)
        if node.document_id not in components_of:
            design = documents[document_number[node.document_id]].design
            components_of[node.document_id] = {
                item.id: item for item in design.components
            }
        component = components_of[node.document_id].get(node.component_id)
        has_children = component is not None and bool(component.occurrence_ids)
        has_bodies = component is not None and bool(component.body_ids)
        named = (node.component_name or "").strip()
        product_definitions.append(
            ProductDefinition(
                id=product_id,
                name=(
                    root_name
                    if node.parent is None
                    else named or f"component {node.component_id}"
                ),
                kind=(
                    "hybrid"
                    if has_children and has_bodies
                    else "assembly"
                    if has_children
                    else "part"
                ),
                source_document_id=document_source[node.document_id],
                default_configuration_id=first_configuration.get(
                    product_id, hidden_configuration.get(product_id)
                ),
                source=SourceRef(
                    document_id=document_source[node.document_id],
                    source_kind="fusion-component",
                    source_id=str(node.component_id),
                ),
                properties={"fusion_component_id": node.component_id},
            )
        )
    if root is None:
        product_definitions.append(
            ProductDefinition(
                id=root_product_id,
                name=stem,
                kind="unknown",
                source_document_id=source_id,
                default_configuration_id=root_configuration_id,
                source=source_ref,
            )
        )
        configurations.append(
            Configuration(
                id=root_configuration_id,
                name="Current",
                product_id=root_product_id,
                body_ids=[],
                occurrence_ids=[],
                source=source_ref,
            )
        )

    # Remaining diagnostics ---------------------------------------------------------
    hidden_instances = sum(node.hidden_here for node in tree)
    hidden_bodies = sum(node.hidden_bodies for node in shown)
    approximations = [item for body in converted for item in body.approximations]
    approximated_curves = sum(
        str(item.get("type", "")).endswith("curve") for item in approximations
    )
    approximated_surfaces = len(approximations) - approximated_curves
    largest_fit = max(
        (float(item.get("fit_tolerance_mm") or 0.0) for item in approximations),
        default=0.0,
    )
    unresolved_links = issue_codes.get("assembly.link_unresolved", 0)
    if converted:
        diagnostics.append(
            _diagnostic(
                "FUSION_UNIT_CM",
                "info",
                "preserved",
                "Fusion stores lengths in centimetres; the package is in millimetres.",
                source_id,
                {"source_unit": SOURCE_UNIT, "target_unit": TARGET_UNIT},
            )
        )
        diagnostics.append(
            _diagnostic(
                "FUSION_EXACT_BREP",
                "info",
                "preserved",
                (
                    "Geometry is the B-Rep the design stores for its current "
                    "bodies, converted to OCCT; exact surfaces are kept."
                ),
                source_id,
                {
                    "bodies_converted": len(solids),
                    "bodies_shown": len(converted),
                    "bodies_with_stored_fits": sum(not b.exact for b in converted),
                },
            )
        )
        if pictures_placed:
            diagnostics.append(
                _diagnostic(
                    "FUSION_CANVASES_SHOWN",
                    "info",
                    "preserved",
                    (
                        f"{pictures_placed} canvas "
                        f"image{'' if pictures_placed == 1 else 's'} of the design "
                        "(pictures placed on a plane) are shown in the "
                        "visualization. They are not geometry and are left out "
                        "of the B-rep."
                    ),
                    source_id,
                    {"canvases": len(source.canvases), "pictures": pictures_placed},
                )
            )
        if skipped_canvases:
            reasons = Counter(str(canvas.reason) for canvas in skipped_canvases)
            diagnostics.append(
                _diagnostic(
                    "FUSION_CANVAS_SKIPPED",
                    "warning",
                    "skipped",
                    (
                        f"{len(skipped_canvases)} canvas "
                        f"image{'' if len(skipped_canvases) == 1 else 's'} of the "
                        "design could not be shown: "
                        + "; ".join(
                            f"{reason} ({count})"
                            for reason, count in reasons.most_common(3)
                        )
                        + "."
                    ),
                    source_id,
                    {"canvases": len(skipped_canvases), "reasons": dict(reasons)},
                )
            )
        if coloured_placements or coloured_faces:
            diagnostics.append(
                _diagnostic(
                    "FUSION_APPEARANCE_COLOURS",
                    "info",
                    "preserved",
                    (
                        "Colours follow the appearances of the design: "
                        f"{coloured_placements} of {body_placements} placed bodies "
                        f"and {coloured_faces} single "
                        f"face{'' if coloured_faces == 1 else 's'} carry a colour. "
                        "Textures and transparency of appearances are not read."
                    ),
                    source_id,
                    {
                        "placements": body_placements,
                        "coloured_placements": coloured_placements,
                        "coloured_faces": coloured_faces,
                        "bodies_with_face_colours": bodies_with_face_colours,
                    },
                )
            )
        else:
            diagnostics.append(
                _diagnostic(
                    "FUSION_APPEARANCE_NOT_READ",
                    "info",
                    "skipped",
                    (
                        "No appearance colour was read from the design; bodies "
                        "use the default colour."
                    ),
                    source_id,
                )
            )
    if hidden_instances or hidden_bodies:
        diagnostics.append(
            _diagnostic(
                "FUSION_HIDDEN",
                "info",
                "skipped",
                (
                    f"{hidden_instances} hidden occurrences and {hidden_bodies} "
                    "hidden bodies are left out of the visualization."
                ),
                source_id,
                {"occurrences": hidden_instances, "bodies": hidden_bodies},
            )
        )
    if unresolved_links:
        diagnostics.append(
            _diagnostic(
                "FUSION_LINK_UNRESOLVED",
                "warning",
                "skipped",
                (
                    "The design places components of linked designs that are not "
                    "in this file; those components are left out."
                ),
                source_id,
                {"kind": source_format},
            )
        )
    if approximations:
        diagnostics.append(
            _diagnostic(
                "FUSION_APPROXIMATED_GEOMETRY",
                "info",
                "approximated",
                (
                    f"{approximated_curves} curves and {approximated_surfaces} "
                    "surfaces defined by a procedure are represented by the "
                    "B-spline fits stored with them (largest fit tolerance "
                    f"{largest_fit:.3g} mm)."
                ),
                source_id,
                {
                    "curves": approximated_curves,
                    "surfaces": approximated_surfaces,
                    "largest_fit_tolerance_mm": largest_fit,
                    "subtypes": dict(
                        Counter(
                            str(item.get("subtype") or item.get("type") or "unknown")
                            for item in approximations
                        ).most_common(12)
                    ),
                },
            )
        )
    for group, code, text in (
        (unsupported, "FUSION_BODY_UNSUPPORTED", "hold geometry that is not converted"),
        (failed, "FUSION_BODY_FAILED", "could not be built"),
    ):
        if group:
            diagnostics.append(
                _diagnostic(
                    code,
                    "warning",
                    "skipped",
                    (
                        f"{len(group)} of {len(classification.bodies)} bodies {text} "
                        "and are left out."
                    ),
                    source_id,
                    {
                        "bodies": len(group),
                        "reasons": dict(
                            Counter(
                                body.reason_key or "unknown" for body in group
                            ).most_common(12)
                        ),
                        "messages": [body.reason for body in group[:8]],
                    },
                )
            )
    if sheets:
        diagnostics.append(
            _diagnostic(
                "FUSION_BODY_SHEET",
                "info",
                "preserved",
                (
                    f"{len(sheets)} bodies are faces that enclose no volume "
                    "(surface bodies) and are shown by their faces."
                ),
                source_id,
                {
                    "bodies": len(sheets),
                    "faces": sum(body.face_count for body in sheets),
                    "indices": [body.index for body in sheets[:50]],
                },
            )
        )
    if faces_only:
        diagnostics.append(
            _diagnostic(
                "FUSION_BODY_FACES_ONLY",
                "warning",
                "approximated",
                (
                    f"{len(faces_only)} of {len(classification.bodies)} bodies did not "
                    "close into a solid and are shown by the faces that could be built."
                ),
                source_id,
                {
                    "bodies": len(faces_only),
                    "faces": sum(body.face_count for body in faces_only),
                    "missing_faces": sum(body.missing_faces for body in faces_only),
                    "reasons": dict(
                        Counter(
                            body.reason_key or "unknown" for body in faces_only
                        ).most_common(12)
                    ),
                    "indices": [body.index for body in faces_only[:50]],
                },
            )
        )
    if incomplete:
        missing_reasons: Counter[str] = Counter()
        for body in incomplete:
            missing_reasons.update(body.missing_reasons)
        diagnostics.append(
            _diagnostic(
                "FUSION_FACES_MISSING",
                "warning",
                "skipped",
                (
                    f"{missing_faces} faces of {len(incomplete)} bodies could not be "
                    "built and are left out."
                ),
                source_id,
                {
                    "faces": missing_faces,
                    "bodies": len(incomplete),
                    "reasons": dict(missing_reasons.most_common(12)),
                    "indices": [body.index for body in incomplete[:50]],
                },
            )
        )
    if skipped:
        diagnostics.append(
            _diagnostic(
                "FUSION_BODY_SKIPPED",
                "warning",
                "skipped",
                (
                    f"{len(skipped)} of {len(classification.bodies)} bodies did not "
                    "close into a solid and are left out: their faces were not built "
                    "within the time allowed."
                ),
                source_id,
                {
                    "bodies": len(skipped),
                    "stored_faces": sum(body.stored_faces for body in skipped),
                    "reasons": dict(
                        Counter(
                            body.solid_code or "unknown" for body in skipped
                        ).most_common(12)
                    ),
                    "indices": [body.index for body in skipped[:50]],
                },
            )
        )
    if missing and not source.kernel_missing:
        diagnostics.append(
            _diagnostic(
                "FUSION_BODY_MISSING",
                "warning",
                "skipped",
                (
                    f"{len(missing)} of {len(classification.bodies)} bodies have no "
                    "readable ASM body in the file and are left out."
                ),
                source_id,
                {
                    "bodies": len(missing),
                    "reasons": dict(
                        Counter(body.code or "unknown" for body in missing)
                    ),
                },
            )
        )
    if not converted and not blocked:
        diagnostics.append(
            _diagnostic(
                "FUSION_NO_GEOMETRY",
                "error",
                "unresolved",
                "No body of the design yielded a displayable shape.",
                source_id,
                {
                    "bodies": len(classification.bodies),
                    "hidden_bodies": hidden_bodies,
                    "hidden_occurrences": hidden_instances,
                    "reasons": dict(classification.unsupported_reasons.most_common(12)),
                },
            )
        )
    if not converted and thumbnail is not None:
        diagnostics.append(
            _diagnostic(
                "FUSION_PREVIEW_ONLY",
                "warning",
                "skipped",
                (
                    "No shape can be displayed; the preview image saved with the "
                    "design is available."
                ),
                source_id,
            )
        )
    if options.strict and not converted:
        if source.read_error is not None:
            reason = "unreadable archive"
        elif not tree:
            reason = "unreadable component tree"
        elif source.kernel_missing:
            reason = "missing geometry kernel"
        else:
            reason = "no displayable body"
        raise FusionReadError(f"{reason} in Fusion design: {source.path}")

    # Package --------------------------------------------------------------------
    metadata: dict[str, Any] = {
        "adapter": ADAPTER_NAME,
        "adapter_version": ADAPTER_VERSION,
        "buildf3d_version": buildf3d_version(),
        "cq_acis_version": cq_acis_version(),
        "source_format": source_format,
        "design_status": source.status,
    }
    preview_length = 0
    if thumbnail is not None:
        preview_record = resources.write_chunks(
            id=f"resource-preview-{name_slug}-{key}",
            name=f"{stem} preview image",
            uri=f"preview/{name_slug}-{key}.{thumbnail.suffix}",
            chunks=(thumbnail.data,),
            media_type=thumbnail.media_type,
            encoding=thumbnail.suffix,
            source=SourceRef(
                document_id=source_id,
                source_kind="fusion-preview",
                source_id=thumbnail.media_type,
            ),
            properties={
                "role": "preview-image",
                "width": thumbnail.width,
                "height": thumbnail.height,
            },
        )
        resource_records.append(preview_record)
        preview_length = len(thumbnail.data)
        metadata["preview_resource_id"] = preview_record.id
    if pictures:
        metadata["pictures"] = pictures
    source_documents = [
        SourceDocument(
            id=source_id,
            name=source.path.name,
            format=source_format,
            uri=source.path.name,
            sha256=source.digest,
            properties={
                "design_status": source.status,
                "documents": len(documents),
                "units": TARGET_UNIT,
                "source_units": SOURCE_UNIT,
            },
        )
    ]
    if package_file:
        used = {node.document_id for node in tree}
        source_documents.extend(
            SourceDocument(
                id=document_source[document.id],
                name=document.id,
                format="f3d",
                uri=document.id,
                properties={
                    "design_status": str(document.design.status),
                    "container": source_id,
                },
            )
            for document in documents
            if document.id in used
        )
    package = CadPackage(
        format="cad3d-ir",
        version=CURRENT_IR_VERSION,
        id=f"package-{source_format}-{key}",
        name=root_name,
        units=UnitSystem(length_unit="mm"),
        coordinate_system=CoordinateSystem(),
        source_documents=source_documents,
        product_definitions=product_definitions,
        configurations=configurations,
        occurrences=occurrences,
        bodies=bodies,
        representations=representations,
        resources=resource_records,
        visualizations=visualizations,
        roots=[
            RootSelection(
                product_id=root_product_id, configuration_id=root_configuration_id
            )
        ],
        metadata=metadata,
    )
    if options.validate:
        validate_package(package)

    up_direction, front_direction = source.up_direction, source.front_direction
    statistics: dict[str, Any] = {
        "source_byte_length": source.byte_length,
        "source_format": source_format,
        "design_status": source.status,
        "up_axis": source.up_axis,
        "up_direction": None if up_direction is None else list(up_direction),
        "front_direction": None if front_direction is None else list(front_direction),
        "read_failed": source.read_error is not None,
        "kernel_missing": source.kernel_missing,
        "documents": len({node.document_id for node in tree}),
        "components": len(seen_products),
        "instances": len(shown),
        "hidden_occurrences": hidden_instances,
        "hidden_bodies": hidden_bodies,
        "unresolved_links": unresolved_links,
        "occurrences": len(occurrences),
        "configurations": len(configurations),
        "body_placements": body_placements,
        "coloured_placements": coloured_placements,
        "coloured_faces": coloured_faces,
        "bodies_with_face_colours": bodies_with_face_colours,
        "bodies": len(classification.bodies),
        "bodies_shown": len(converted),
        "bodies_converted": len(solids),
        "bodies_sheet": len(sheets),
        "bodies_faces_only": len(faces_only),
        # The name of ``bodies_sheet`` up to 0.1.2, when such bodies were left out.
        "bodies_open_shell": len(sheets),
        "bodies_unsupported": len(unsupported),
        "bodies_failed": len(failed),
        "bodies_skipped": len(skipped),
        "bodies_missing": len(missing),
        "unsupported_reasons": dict(classification.unsupported_reasons),
        "faces_only_reasons": dict(
            Counter(body.reason_key or "unknown" for body in faces_only)
        ),
        "missing_faces": missing_faces,
        "design_issues": dict(issue_codes),
        "approximated_curves": approximated_curves,
        "approximated_surfaces": approximated_surfaces,
        "largest_fit_tolerance_mm": largest_fit,
        "faces": sum(body.face_count for body in converted),
        "unique_meshes": len(shapes_by_key),
        "triangles": 0 if glb_result is None else glb_result.triangle_count,
        "line_segments": 0 if glb_result is None else glb_result.line_segment_count,
        "vertices": 0 if glb_result is None else glb_result.vertex_count,
        "nodes": 0 if glb_result is None else glb_result.node_count,
        "materials": 0 if glb_result is None else glb_result.material_count,
        "visualization_byte_length": 0
        if glb_result is None
        else len(glb_result.payload),
        "canvases": len(source.canvases),
        "canvases_skipped": len(skipped_canvases),
        "pictures": pictures_placed,
        "preview_byte_length": preview_length,
        "linear_deflection_mm": linear_deflection,
        "read_seconds": round(source.read_seconds, 3),
        "convert_seconds": round(source.convert_seconds, 3),
    }
    return ImportResult(package=package, diagnostics=diagnostics, statistics=statistics)


__all__ = [
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "BREP_ENCODING",
    "BREP_MEDIA_TYPE",
    "SIGNATURE",
    "SOURCE_FORMATS",
    "BodyRecord",
    "Classification",
    "Failure",
    "FusionImporter",
    "FusionSource",
    "Instance",
    "Placement",
    "PreviewImage",
    "buildf3d_version",
    "classify",
    "cq_acis_version",
    "display_hex",
    "instances",
    "inverse_rigid",
    "is_zip_archive",
    "linear_colour",
    "map_source",
    "placements",
    "read_source",
    "transform_matrix",
]
