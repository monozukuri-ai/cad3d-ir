"""ACIS and ShapeManager model (SAT / SAB / SMT / SMB) importer for cad3d-ir.

cq-acis reads the text or the binary form of a model and converts each body
into an exact OCCT shape. The adapter writes one glTF binary with the same
conventions as the STEP adapter: the file is one part and every body is one
node. A model stores no assembly, so there are no placements; the transform
of a body is applied to its shape.

Lengths are converted from the unit the header states to millimetres. A body
that stores faces without a volume (a sheet) is shown by its faces, and so is
a body whose faces could not be closed into a solid: the faces that could be
built are kept and the others are counted. Colours follow the attributes of
the body and of its faces.
"""

from __future__ import annotations

import hashlib
import math
import re
import time
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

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
    ProductDefinition,
    RepresentationDerivation,
    RootSelection,
    SourceDocument,
    SourceRef,
    UnitSystem,
    Visualization,
)
from cad3d_ir_step.shapes import (
    IDENTITY,
    Bounds,
    GlbNode,
    Rgba,
    brep_bytes,
    build_glb,
    diagonal,
    merge_bounds,
)

from cad3d_ir_acis.errors import (
    AcisImportError,
    AcisReadError,
    UnsupportedIRVersionError,
)

ADAPTER_NAME = "cad3d-ir-acis"
ADAPTER_VERSION = "0.1.0"
#: The name of the family; ``kind`` tells the four forms apart.
SOURCE_FORMAT = "sat"
#: ``sat`` and ``smt`` are text, ``sab`` and ``smb`` binary; ``smt`` and
#: ``smb`` are the forms of Autodesk ShapeManager.
SOURCE_KINDS = ("sat", "sab", "smt", "smb")
SUFFIXES = frozenset({".sat", ".sab", ".smt", ".smb"})
BREP_MEDIA_TYPE = "application/vnd.opencascade.brep"
BREP_ENCODING = "occt-brep-ascii-v1"
ACIS_BINARY_SIGNATURE = b"ACIS BinaryFile"
ASM_BINARY_SIGNATURE = b"ASM BinaryFile"
TARGET_UNIT = "mm"
#: Bytes of a file that :func:`sniff` needs.
SNIFF_BYTES = 4096
#: The first save format of ShapeManager; lower numbers are ACIS.
ASM_FIRST_SAVE_FORMAT = 20800

_SLUG_RE = re.compile(r"[^a-z0-9]+")
# The first header line of the text form: save format, record count, entity
# count and history flag.
_FIRST_LINE = re.compile(rb"[ \t]*(\d{3,5})[ \t]+-?\d+[ \t]+-?\d+[ \t]+-?\d+[ \t]*")
_COUNTED_STRING = re.compile(rb"[ \t]*@?\d+[ \t]")
_SHEET_CODES = frozenset({"geometry.shell_open", "geometry.sewing_no_shell"})
_ATTRIBUTE_CHAIN_LIMIT = 4096
_TOPOLOGY_LIMIT = 4_000_000
_NAME_LIMIT = 120
_RGB_ATTRIBUTE = "rgb_color-st-attrib"
_INDEX_ATTRIBUTE = "color-adesk-attrib"
_TRUE_COLOUR_ATTRIBUTE = "truecolor-adesk-attrib"
_PLAIN_NAME_ATTRIBUTE = "name_attrib-gen-attrib"
_KEYED_NAME_ATTRIBUTES = frozenset(
    {
        "string_attrib-name_attrib-gen-attrib",
        "wstring_attrib-name_attrib-gen-attrib",
    }
)
#: Keys under which writers store the name of a body, in the order they win.
_NAME_KEYS = ("ATTRIB_XACIS_NAME", "HKS_PART_NAME", "NameOfBody")
# Millimetres per unit of the header, for the message of a diagnostic.
_UNIT_NAMES = {
    1.0: "mm",
    10.0: "cm",
    1000.0: "m",
    25.4: "inch",
    304.8: "ft",
    0.001: "micrometre",
}
_ACI_LEVELS = (255, 204, 153, 127, 76)
_ACI_GREYS = (51, 80, 105, 130, 190, 255)


def cq_acis_version() -> str:
    try:
        return version("cq-acis")
    except PackageNotFoundError:  # pragma: no cover - editable checkouts
        return "unknown"


def _kit() -> Any:
    try:
        import cq_acis
    except ImportError as exc:
        raise AcisImportError(
            "cad3d-ir-acis needs cq-acis, which requires Python 3.11 or later"
        ) from exc
    return cq_acis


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


def _short(reason: Any) -> str:
    text = " ".join(str(reason).split())
    return text if len(text) <= 160 else text[:157] + "..."


def sniff(head: bytes) -> str | None:
    """The form of the ACIS model that ``head`` starts, or ``None``.

    ``sab`` and ``smb`` are told by the binary signature. The text form has
    none: it starts with a line of four integers, the save format first, and
    from save format 200 on a counted string follows. ``sat`` is ACIS text
    and ``smt`` ShapeManager text (save format 20800 and later). The suffix
    of the file takes no part: an ``.smb`` file may as well be a Gerber
    layer, which this returns ``None`` for.
    """
    if head.startswith(ACIS_BINARY_SIGNATURE):
        return "sab"
    if head.startswith(ASM_BINARY_SIGNATURE):
        return "smb"
    text = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
    lines = [line for line in re.split(rb"\r\n|\r|\n", text) if line.strip()]
    if not lines:
        return None
    match = _FIRST_LINE.fullmatch(lines[0])
    if match is None:
        return None
    save_format = int(match.group(1))
    if not (
        105 <= save_format <= 9999 or ASM_FIRST_SAVE_FORMAT <= save_format <= 29999
    ):
        return None
    if save_format >= 200 and not (
        len(lines) > 1 and _COUNTED_STRING.match(lines[1]) is not None
    ):
        return None
    return "smt" if save_format >= ASM_FIRST_SAVE_FORMAT else "sat"


@dataclass(frozen=True, slots=True)
class Failure:
    """A cq-acis failure reduced to a code and its message."""

    code: str
    message: str

    @property
    def limit(self) -> bool:
        return "limit" in self.code

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message}


def _failure(exc: BaseException, default: str) -> Failure:
    message = _short(str(exc))
    return Failure("acis.limit" if "limit" in message.lower() else default, message)


#: What a face of the next body is taken to cost, as a multiple of what the
#: faces converted so far have cost on average. A body that does not close is
#: built twice (as a solid, then face by face), and faces on spline surfaces
#: take several times as long as planar ones.
_ESTIMATE_MARGIN = 2.0
#: The faces that must have been converted before their cost is used to judge
#: the next body. A first small body that happens to be slow says little about
#: a large one after it.
_ESTIMATE_MIN_FACES = 100


@dataclass(frozen=True, slots=True)
class AcisLimits:
    """Ceilings of one read.

    A file above ``max_bytes`` is not parsed. ``seconds`` bounds the
    conversion of the bodies: a body is not started once that time has
    passed, nor when it is not expected to end within it, judging by twice
    the time the faces converted so far have taken per face (once a hundred
    faces have been converted); it is reported as skipped. One body is never
    interrupted, so a body that takes longer than expected ends after the
    time allowed.
    """

    max_bytes: int = 256 * 1024 * 1024
    seconds: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.max_bytes, bool) or self.max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if self.seconds is not None and not (
            math.isfinite(self.seconds) and self.seconds > 0.0
        ):
            raise ValueError("seconds must be a positive finite number")


# -- colours and names ------------------------------------------------------------


def linear_colour(red: float, green: float, blue: float) -> Rgba:
    """A display (sRGB) colour as the linear RGBA glTF and OCCT hold."""

    def channel(item: float) -> float:
        item = min(max(float(item), 0.0), 1.0)
        if item <= 0.04045:
            return item / 12.92
        return ((item + 0.055) / 1.055) ** 2.4

    return (channel(red), channel(green), channel(blue), 1.0)


def display_hex(colour: Rgba) -> str:
    """``#rrggbb`` of a linear colour, as the model shows it."""

    def channel(item: float) -> int:
        item = min(max(item, 0.0), 1.0)
        shown = 12.92 * item if item <= 0.0031308 else 1.055 * item ** (1 / 2.4) - 0.055
        return round(min(max(shown, 0.0), 1.0) * 255)

    return "#{:02x}{:02x}{:02x}".format(*(channel(item) for item in colour[:3]))


def _aci_palette() -> dict[int, tuple[int, int, int]]:
    """RGB of the AutoCAD colour numbers 1-255.

    The 24 hues of 10-249 at five levels, the odd numbers half-way to white,
    and the grey ramp 250-255.
    """
    table: dict[int, tuple[int, int, int]] = {
        1: (255, 0, 0),
        2: (255, 255, 0),
        3: (0, 255, 0),
        4: (0, 255, 255),
        5: (0, 0, 255),
        6: (255, 0, 255),
        7: (255, 255, 255),
        8: (128, 128, 128),
        9: (192, 192, 192),
    }
    for number in range(10, 250):
        sector, fraction = divmod((number - 10) // 10 * 15.0 / 60.0, 1.0)
        rise, fall = 255.0 * fraction, 255.0 * (1.0 - fraction)
        full: tuple[float, ...] = (
            (255.0, rise, 0.0),
            (fall, 255.0, 0.0),
            (0.0, 255.0, rise),
            (0.0, fall, 255.0),
            (rise, 0.0, 255.0),
            (255.0, 0.0, fall),
        )[int(sector)]
        if number % 2:
            full = tuple((channel + 255.0) / 2.0 for channel in full)
        level = _ACI_LEVELS[(number % 10) // 2]
        table[number] = tuple(int(channel * level / 255.0) for channel in full)  # type: ignore[assignment]
    for number, grey in zip(range(250, 256), _ACI_GREYS, strict=True):
        table[number] = (grey, grey, grey)
    return table


_ACI_RGB = _aci_palette()


def index_colour(number: Any) -> Rgba | None:
    """The colour of an AutoCAD colour number.

    0 (by block), 256 (by layer) and 7 (the foreground colour, black or
    white with the background) name no colour of their own.
    """
    if isinstance(number, bool) or not isinstance(number, int):
        return None
    if number == 7:
        return None
    rgb = _ACI_RGB.get(number)
    if rgb is None:
        return None
    return linear_colour(*(channel / 255.0 for channel in rgb))


def true_colour(value: Any) -> Rgba | None:
    """The colour of an AutoCAD true-colour value (method byte, then RGB)."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    value &= 0xFFFFFFFF
    method = value >> 24
    if method == 0xC2:
        return linear_colour(
            ((value >> 16) & 0xFF) / 255.0,
            ((value >> 8) & 0xFF) / 255.0,
            (value & 0xFF) / 255.0,
        )
    if method == 0xC3:
        return index_colour(value & 0xFF)
    return None


def rgb_colour(values: Any, save_format: int) -> Rgba | None:
    """The colour of an ``rgb_color-st-attrib`` record.

    ``values`` are the fields after the owner. ACIS 16 and later put a run of
    flags in front of the three channels; ShapeManager 22500 and later put an
    integer behind them.
    """
    fields = list(values)
    if len(fields) < 3:
        return None
    if len(fields) == 3 or save_format >= ASM_FIRST_SAVE_FORMAT:
        channels = fields[:3]
    else:
        channels = fields[-3:]
    numbers: list[float] = []
    for item in channels:
        if isinstance(item, bool) or not isinstance(item, int | float):
            return None
        number = float(item)
        if not math.isfinite(number) or not 0.0 <= number <= 1.0:
            return None
        numbers.append(number)
    return linear_colour(*numbers)


def _raw(entity: Any) -> Any:
    return getattr(entity, "raw", entity)


def _attributes(model: Any, entity: Any) -> Iterator[Any]:
    """The attribute records of an entity, in the order of its chain."""
    entities = model.entities
    try:
        reference = _raw(entity).attributes
        for _ in range(_ATTRIBUTE_CHAIN_LIMIT):
            if reference.is_null:
                return
            raw = _raw(entities[reference.index])
            yield raw
            reference = raw.values[0]
    except (AttributeError, IndexError, TypeError):
        return


def _text(value: str) -> str:
    """A stored string as text.

    The text form is read one character per byte. A name outside ASCII is
    UTF-8 in files of current writers and the code page of the writer in
    older ones; Shift_JIS is tried for those.
    """
    if value.isascii():
        return value
    try:
        data = value.encode("latin-1")
    except UnicodeEncodeError:
        return value
    for encoding in ("utf-8", "cp932"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return value


def _clean_name(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(_text(value).split())
    if not text or not text.strip("?"):
        return None
    return text[:_NAME_LIMIT]


def colour_of(model: Any, entity: Any) -> Rgba | None:
    """The colour that the attributes of one entity give it.

    A true colour wins over an RGB attribute and that over a colour number.
    """
    save_format = int(model.metadata.save_version or 0)
    true: Rgba | None = None
    rgb: Rgba | None = None
    index: Rgba | None = None
    for raw in _attributes(model, entity):
        kind = str(raw.type_name)
        fields = raw.values[3:]
        if kind == _TRUE_COLOUR_ATTRIBUTE and true is None and fields:
            true = true_colour(fields[0])
        elif kind == _RGB_ATTRIBUTE and rgb is None:
            rgb = rgb_colour(fields, save_format)
        elif kind == _INDEX_ATTRIBUTE and index is None and fields:
            index = index_colour(fields[0])
    return true or rgb or index


def name_of(model: Any, entity: Any) -> str | None:
    """The name a writer attached to an entity, or ``None``.

    A name stored under one of the keys of :data:`_NAME_KEYS` wins over a
    plain name attribute.
    """
    kit = _kit()
    keyed: dict[str, str] = {}
    plain: str | None = None
    for raw in _attributes(model, entity):
        kind = str(raw.type_name)
        strings = [
            item.value for item in raw.values[3:] if isinstance(item, kit.CountedString)
        ]
        if kind in _KEYED_NAME_ATTRIBUTES:
            if len(strings) >= 2 and strings[0] in _NAME_KEYS:
                keyed.setdefault(strings[0], strings[1])
        elif kind == _PLAIN_NAME_ATTRIBUTE and plain is None and strings:
            plain = strings[0]
    for key in _NAME_KEYS:
        name = _clean_name(keyed.get(key))
        if name is not None:
            return name
    return _clean_name(plain)


# -- source -----------------------------------------------------------------------


@dataclass(slots=True)
class BodyRecord:
    """One stored body with its converted shape and outcome.

    ``status`` is ``converted`` (a valid solid), ``sheet`` (the faces of a
    body that encloses no volume), ``faces`` (the faces that could be built
    of a body that did not close into a solid), ``wire`` (a body without
    faces), ``unsupported`` (geometry the converter does not build),
    ``failed`` or ``skipped`` (not started within the time allowed). Only the
    first three have a ``shape``.
    """

    index: int
    entity_index: int
    name: str | None = None
    shape: Any | None = None
    status: str = "failed"
    code: str | None = None
    reason: str | None = None
    stored_faces: int = 0
    face_count: int = 0
    missing_faces: int = 0
    #: Converter codes of the faces that could not be built, with their counts.
    missing_reasons: dict[str, int] = field(default_factory=dict)
    volume_mm3: float | None = None
    area_mm2: float | None = None
    bounds: Bounds | None = None
    colour: Rgba | None = None
    face_colours: dict[int, Rgba] = field(default_factory=dict)
    approximations: tuple[dict[str, Any], ...] = ()
    seconds: float = 0.0

    @property
    def key(self) -> str:
        return f"body-{self.index}"

    @property
    def label(self) -> str:
        return self.name or f"Body_{self.index}"

    @property
    def exact(self) -> bool:
        """No stored B-spline fit stands in for the body's geometry."""
        return not self.approximations

    @property
    def solid(self) -> bool:
        return self.status == "converted"

    @property
    def reason_key(self) -> str | None:
        return self.code


@dataclass(slots=True)
class AcisSource:
    """One ACIS model as cq-acis reads and converts it."""

    path: Path
    digest: str
    byte_length: int
    kind: str
    model: Any | None
    read_error: Failure | None
    bodies: list[BodyRecord]
    kernel_missing: bool
    read_seconds: float
    convert_seconds: float

    @property
    def metadata(self) -> Any | None:
        return None if self.model is None else self.model.metadata

    @property
    def save_format(self) -> int | None:
        metadata = self.metadata
        if metadata is None or metadata.save_version is None:
            return None
        return int(metadata.save_version)

    @property
    def product(self) -> str | None:
        metadata = self.metadata
        value = None if metadata is None else metadata.product_id
        return None if value is None else _text(str(value)).strip() or None

    @property
    def modeler(self) -> str | None:
        metadata = self.metadata
        value = None if metadata is None else metadata.modeler_version
        return None if value is None else _text(str(value)).strip() or None

    @property
    def units_mm(self) -> float | None:
        """Millimetres per stored length unit, or ``None`` when the header has none."""
        metadata = self.metadata
        value = None if metadata is None else metadata.units_mm
        return None if value is None else float(value)

    @property
    def codes(self) -> set[str]:
        """Codes of the diagnostics cq-acis attached to the model."""
        if self.model is None:
            return set()
        return {str(item.code) for item in self.model.diagnostics}

    @property
    def version_unverified(self) -> bool:
        return "version.unverified" in self.codes


def _chain(model: Any, first: Any, kind: type, follow: str) -> Iterator[Any]:
    """The entities of a ``next`` chain that are of ``kind``."""
    entities = model.entities
    seen: set[int] = set()
    reference = first
    while not reference.is_null and reference.index not in seen:
        if len(seen) > _TOPOLOGY_LIMIT:
            return
        seen.add(reference.index)
        try:
            entity = entities[reference.index]
        except IndexError:
            return
        if not isinstance(entity, kind):
            return
        yield entity
        reference = getattr(entity, follow)


def stored_faces(model: Any, body: Any) -> list[Any] | None:
    """The faces of a body as its lumps and shells list them.

    ``None`` when a shell keeps faces in subshells, which this does not walk.
    """
    kit = _kit()
    faces: list[Any] = []
    for lump in _chain(model, body.lump, kit.LumpEntity, "next_lump"):
        for shell in _chain(model, lump.shell, kit.ShellEntity, "next_shell"):
            if not shell.subshell.is_null:
                return None
            faces.extend(_chain(model, shell.face, kit.FaceEntity, "next_face"))
    return faces


def _strict_chain(model: Any, first: Any, kind: type, follow: str) -> list[Any] | None:
    """The entities of a ``next`` chain or ring; ``None`` if one is not of ``kind``."""
    entities = model.entities
    found: list[Any] = []
    seen: set[int] = set()
    reference = first
    while not reference.is_null and reference.index not in seen:
        if len(seen) > _TOPOLOGY_LIMIT:
            return None
        seen.add(reference.index)
        try:
            entity = entities[reference.index]
        except IndexError:
            return None
        if not isinstance(entity, kind):
            return None
        found.append(entity)
        reference = getattr(entity, follow)
    return found


def _shell_parts(model: Any, shell: Any) -> tuple[int, bool] | None:
    """The parts of a shell and whether an edge of it is shared by more than two faces.

    A part is a group of faces that edges with exactly two uses connect.
    ``None`` when the shell is not stored as decoded faces, loops and coedges.
    """
    kit = _kit()
    if not shell.subshell.is_null:
        return None
    faces = _strict_chain(model, shell.face, kit.FaceEntity, "next_face")
    if faces is None:
        return None
    users: dict[int, list[int]] = {}
    for face in faces:
        loops = _strict_chain(model, face.loop, kit.LoopEntity, "next_loop")
        if loops is None:
            return None
        for loop in loops:
            coedges = _strict_chain(model, loop.coedge, kit.CoedgeEntity, "next_coedge")
            if coedges is None:
                return None
            for coedge in coedges:
                if coedge.edge.is_null:
                    return None
                users.setdefault(int(coedge.edge.index), []).append(int(face.index))
    parent = {int(face.index): int(face.index) for face in faces}

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    shared = False
    for faces_of_edge in users.values():
        if len(faces_of_edge) > 2:
            shared = True
        elif len(faces_of_edge) == 2:
            parent[root(faces_of_edge[0])] = root(faces_of_edge[1])
    return len({root(index) for index in parent}), shared


def split_solids(model: Any, body: Any) -> int | None:
    """The solids a body converts to when its parts only touch along an edge.

    An edge that more than two faces of a shell share joins closed parts that
    touch there (two blocks along a line). The faces at such an edge can be
    sewn in more than one way, and a wrong pairing still closes: the parts
    come out merged, some of them inside out. The outer shell of every lump
    gives one solid per part, and a conversion that returns another number of
    solids paired the faces wrongly.

    ``None`` when no edge is shared by more than two faces, and when a shell
    is not stored as decoded loops and coedges, which this does not walk.
    """
    kit = _kit()
    lumps = _strict_chain(model, body.lump, kit.LumpEntity, "next_lump")
    if not lumps:
        return None
    expected = 0
    shared = False
    for lump in lumps:
        shells = _strict_chain(model, lump.shell, kit.ShellEntity, "next_shell")
        if not shells:
            return None
        for position, shell in enumerate(shells):
            parts = _shell_parts(model, shell)
            if parts is None:
                return None
            count, shell_shared = parts
            shared = shared or shell_shared
            if position == 0:
                expected += count
    return expected if shared else None


def _face_owner_colour(
    model: Any, face: Any, cache: dict[int, Rgba | None]
) -> Rgba | None:
    """The colour of the shell or the lump a face belongs to."""
    entities = model.entities
    kit = _kit()
    try:
        shell = entities[face.shell.index] if not face.shell.is_null else None
        owners = [shell]
        if isinstance(shell, kit.ShellEntity) and not shell.lump.is_null:
            owners.append(entities[shell.lump.index])
    except (AttributeError, IndexError):
        return None
    for owner in owners:
        if owner is None:
            continue
        index = int(_raw(owner).index)
        if index not in cache:
            cache[index] = colour_of(model, owner)
        if cache[index] is not None:
            return cache[index]
    return None


def _measure(record: BodyRecord, shape: Any) -> None:
    box = shape.BoundingBox()
    record.shape = shape.wrapped
    record.face_count = len(shape.Faces())
    record.area_mm2 = float(shape.Area())
    record.bounds = (
        (float(box.xmin), float(box.ymin), float(box.zmin)),
        (float(box.xmax), float(box.ymax), float(box.zmax)),
    )


def _paint(
    record: BodyRecord, model: Any, positions: dict[int, int], body_colour: Rgba | None
) -> None:
    """Give the faces of a shape the colours of their stored faces.

    ``positions`` maps the ``TopExp.MapShapes`` index of a face to the entity
    index of its stored face. A face takes its own colour, else the one of its
    shell or lump; the colour of the body is kept on the record.
    """
    record.colour = body_colour
    entities = model.entities
    owners: dict[int, Rgba | None] = {}
    for position, entity_index in positions.items():
        try:
            face = entities[entity_index]
        except IndexError:
            continue
        colour = colour_of(model, face) or _face_owner_colour(model, face, owners)
        if colour is not None and colour != body_colour:
            record.face_colours[int(position)] = colour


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


def _convert_body(
    kit: Any, converter: Any, model: Any, record: BodyRecord, body: Any
) -> None:
    """Convert one body: a solid, else its faces."""
    started = time.perf_counter()
    fits_before = len(getattr(converter, "approximations", ()))
    faces = stored_faces(model, body)
    record.stored_faces = 0 if faces is None else len(faces)
    record.name = name_of(model, body)
    body_colour = colour_of(model, body)
    sheet = bool(faces) and all(bool(face.double_sided) for face in faces)
    first: Any | None = None
    try:
        if faces is not None and not faces:
            record.status = "wire"
            record.code = "acis.body_without_faces"
            record.reason = "the body holds no face"
            return
        if not sheet:
            try:
                shape = converter.convert_body(body)
                solids = shape.Solids()
                # The number of solids is checked first, so that a wrong pairing
                # is reported the same way whichever volume it happens to give.
                expected = split_solids(model, body)
                if expected is not None and len(solids) != expected:
                    raise kit.CadQueryConversionError(
                        "the faces at an edge that more than two faces share were "
                        f"sewn into {len(solids)} solids; the body holds {expected} "
                        "parts",
                        code="geometry.non_manifold_split",
                    )
                volume = float(shape.Volume())
                if (
                    not shape.isValid()
                    or not solids
                    or not math.isfinite(volume)
                    or any(not float(solid.Volume()) > 0.0 for solid in solids)
                ):
                    raise kit.CadQueryConversionError(
                        "invalid or non-positive solid", code="geometry.body_invalid"
                    )
                _measure(record, shape)
                record.status = "converted"
                record.volume_mm3 = volume
                _paint(record, model, dict(converter.source_faces(shape)), body_colour)
                return
            except kit.CadQueryConversionError as exc:
                first = exc
        try:
            result = converter.convert_body_faces(body)
        except kit.CadQueryConversionError as exc:
            failure = first or exc
            code = str(getattr(failure, "code", "") or "geometry.conversion_failed")
            record.status = "unsupported" if code.endswith("unsupported") else "failed"
            record.code = code
            record.reason = _short(failure)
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
        first_code = None if first is None else str(getattr(first, "code", "") or "")
        complete = not result.failures
        if sheet or (complete and first_code in _SHEET_CODES):
            record.status = "sheet"
        else:
            record.status = "faces"
        if first is not None:
            record.code = first_code or "geometry.conversion_failed"
            record.reason = _short(first)
        elif result.failures:
            _, error = result.failures[0]
            record.code = str(getattr(error, "code", "") or "geometry.face_failed")
            record.reason = _short(error)
        _paint(record, model, _face_positions(shape.wrapped, result.faces), body_colour)
    except ImportError:
        raise
    except Exception as exc:  # noqa: BLE001 - an OCCT failure is reported per body
        record.shape = None
        record.status = "failed"
        record.code = "geometry.conversion_failed"
        record.reason = _short(f"{type(exc).__name__}: {exc}")
    finally:
        fits = getattr(converter, "approximations", ())
        record.approximations = tuple(dict(item) for item in fits[fits_before:])
        record.seconds = time.perf_counter() - started


def read_source(
    path: Path | str,
    *,
    limits: AcisLimits | None = None,
    convert: bool = True,
) -> AcisSource:
    """Read one ACIS model and (optionally) convert its bodies to OCCT.

    The form is told from the content (:func:`sniff`), not from the suffix. A
    file cq-acis cannot read and a missing geometry kernel are kept on the
    result (``read_error``, ``kernel_missing``); only a path that does not
    start an ACIS model raises.
    """
    source_path = Path(path)
    if not source_path.is_file():
        raise AcisReadError(f"ACIS source is not a file: {source_path}")
    kit = _kit()
    limits = limits or AcisLimits()
    digest, byte_length = hash_file(source_path)
    with source_path.open("rb") as stream:
        head = stream.read(SNIFF_BYTES)
    kind = sniff(head)
    if kind is None:
        raise AcisReadError(
            "not an ACIS model (neither the header of the text form nor a "
            f"binary signature): {source_path}"
        )

    model: Any | None = None
    read_error: Failure | None = None
    started = time.perf_counter()
    if byte_length > limits.max_bytes:
        read_error = Failure(
            "acis.limit",
            f"the file has {byte_length} bytes; the limit is {limits.max_bytes}",
        )
    else:
        try:
            data = source_path.read_bytes()
            if kind in {"sab", "smb"}:
                model = kit.parse_sab_model(data, source_id=source_path.name)
            else:
                model = kit.parse_sat_model(data)
        except (ValueError, OSError) as exc:
            read_error = _failure(exc, "acis.unreadable")
    read_seconds = time.perf_counter() - started

    records: list[BodyRecord] = []
    kernel_missing = False
    convert_seconds = 0.0
    if model is not None:
        bodies = list(model.bodies())
        records = [
            BodyRecord(index=position, entity_index=int(_raw(body).index))
            for position, body in enumerate(bodies, start=1)
        ]
        if convert and bodies:
            started = time.perf_counter()
            try:
                converter = kit.CadQueryConverter(model, backend="occt")
                # The seconds and faces of the bodies converted so far: what a
                # face has cost, to tell whether the next body can end in time.
                spent_seconds = 0.0
                spent_faces = 0
                for record, body in zip(records, bodies, strict=True):
                    reason = None
                    if limits.seconds is not None:
                        left = limits.seconds - (time.perf_counter() - started)
                        if left <= 0.0:
                            reason = "not started within the time allowed"
                        elif spent_faces >= _ESTIMATE_MIN_FACES:
                            faces = stored_faces(model, body)
                            expected = (
                                _ESTIMATE_MARGIN
                                * spent_seconds
                                / spent_faces
                                * max(len(faces or ()), 1)
                            )
                            if expected > left:
                                reason = "not expected to end within the time allowed"
                    if reason is not None:
                        record.status = "skipped"
                        record.code = "acis.time_limit"
                        record.reason = reason
                        record.name = name_of(model, body)
                        continue
                    _convert_body(kit, converter, model, record, body)
                    spent_seconds += record.seconds
                    spent_faces += max(record.stored_faces, 1)
            except ImportError as exc:
                kernel_missing = True
                for record in records:
                    record.shape = None
                    record.status = "failed"
                    record.code = "acis.kernel_missing"
                    record.reason = _short(exc)
            convert_seconds = time.perf_counter() - started
    return AcisSource(
        path=source_path,
        digest=digest,
        byte_length=byte_length,
        kind=kind,
        model=model,
        read_error=read_error,
        bodies=records,
        kernel_missing=kernel_missing,
        read_seconds=read_seconds,
        convert_seconds=convert_seconds,
    )


# -- classification -----------------------------------------------------------------


@dataclass(slots=True)
class Classification:
    """What each stored body contributes."""

    bodies: list[BodyRecord] = field(default_factory=list)
    unsupported_reasons: Counter[str] = field(default_factory=Counter)

    @property
    def converted(self) -> list[BodyRecord]:
        """Bodies with a shape: solids, sheets and bodies shown by their faces."""
        return [body for body in self.bodies if body.shape is not None]

    @property
    def solids(self) -> list[BodyRecord]:
        return [body for body in self.converted if body.solid]

    def with_status(self, status: str) -> list[BodyRecord]:
        return [body for body in self.bodies if body.status == status]


def classify(source: AcisSource) -> Classification:
    """Group the bodies of a source by their outcome."""
    result = Classification(bodies=list(source.bodies))
    for body in source.bodies:
        if body.status in {"unsupported", "failed"} and body.reason_key is not None:
            result.unsupported_reasons[body.reason_key] += 1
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


def unit_name(units_mm: float | None) -> str | None:
    """The name of a header unit (``m`` for 1000), when it is a common one."""
    if units_mm is None:
        return None
    for value, name in _UNIT_NAMES.items():
        if math.isclose(units_mm, value, rel_tol=1e-9):
            return name
    return None


class AcisImporter:
    """Importer for ACIS and ShapeManager models.

    The suffixes are ``.sat``, ``.sab``, ``.smt`` and ``.smb``; the form is
    read from the content. ``limits`` is an :class:`AcisLimits`. The adapter
    needs ``cq-acis[occt]``, which the distribution requires on Python 3.11
    and later.
    """

    format_name = SOURCE_FORMAT
    suffixes = SUFFIXES

    def __init__(self, *, limits: AcisLimits | None = None) -> None:
        self.limits = limits

    @property
    def accepted_suffixes(self) -> frozenset[str]:
        return self.suffixes

    def probe(self, path: Path) -> float:
        """Return a bounded confidence from the content and the suffix.

        The binary forms carry a signature. The text form only has a header
        of numbers, so a text file without one of the suffixes gets a low
        confidence.
        """
        source_path = Path(path)
        try:
            if not source_path.is_file():
                return 0.0
            with source_path.open("rb") as stream:
                head = stream.read(SNIFF_BYTES)
        except OSError:
            return 0.0
        kind = sniff(head)
        if kind is None:
            return 0.0
        if source_path.suffix.lower() in self.suffixes:
            return 0.95
        return 0.9 if kind in {"sab", "smb"} else 0.2

    def import_file(
        self,
        path: Path,
        *,
        options: ImportOptions,
        resources: ResourceWriter,
    ) -> ImportResult:
        """Map one ACIS model to a package with its bodies."""
        if options.ir_version != CURRENT_IR_VERSION:
            raise UnsupportedIRVersionError(
                f"{ADAPTER_NAME} supports IR {CURRENT_IR_VERSION}, "
                f"not {options.ir_version}"
            )
        source = read_source(path, limits=self.limits)
        return map_source(source, options=options, resources=resources)


def map_source(
    source: AcisSource,
    *,
    options: ImportOptions,
    resources: ResourceWriter,
) -> ImportResult:
    """Map an already read :class:`AcisSource` to an :class:`ImportResult`."""
    key = source.digest[:12]
    stem = source.path.stem or "model"
    name_slug = slug(stem)
    source_id = f"source-{SOURCE_FORMAT}-{key}"
    save_format = source.save_format
    profile = {
        "kind": source.kind,
        "save_format": save_format,
        "product": source.product,
        "modeler": source.modeler,
        "units_mm": source.units_mm,
    }
    source_ref = SourceRef(
        document_id=source_id,
        source_kind="acis-model",
        source_id=None if save_format is None else f"save-format-{save_format}",
    )
    diagnostics: list[ImportDiagnostic] = []
    classification = classify(source)
    converted = classification.converted
    solids = classification.solids
    sheets = [body for body in converted if body.status == "sheet"]
    faces_only = [body for body in converted if body.status == "faces"]
    wires = classification.with_status("wire")
    unsupported = classification.with_status("unsupported")
    failed = classification.with_status("failed")
    skipped = classification.with_status("skipped")
    total = len(classification.bodies)

    # Read and conversion state --------------------------------------------------
    blocked = True
    if source.read_error is not None:
        failure = source.read_error
        diagnostics.append(
            _diagnostic(
                "ACIS_LIMIT" if failure.limit else "ACIS_READ_FAILED",
                "error",
                "unresolved",
                (
                    f"cq-acis stopped at a resource limit: {failure.message}"
                    if failure.limit
                    else f"cq-acis could not read the model: {failure.message}"
                ),
                source_id,
                {**profile, **failure.as_dict()},
            )
        )
    elif source.kernel_missing:
        diagnostics.append(
            _diagnostic(
                "ACIS_KERNEL_MISSING",
                "error",
                "unresolved",
                (
                    "The geometry kernel is not installed (cq-acis's occt extra); "
                    "the bodies cannot be converted."
                ),
                source_id,
            )
        )
    elif total == 0:
        diagnostics.append(
            _diagnostic(
                "ACIS_NO_BODY",
                "error",
                "unresolved",
                "The model holds no body.",
                source_id,
                profile,
            )
        )
    else:
        blocked = False
    if source.version_unverified:
        diagnostics.append(
            _diagnostic(
                "ACIS_VERSION_UNVERIFIED",
                "warning",
                "preserved",
                (
                    f"Save format {save_format} is read with the record layouts of "
                    "the formats next to it; no file of this format was verified."
                ),
                source_id,
                profile,
            )
        )
    units_mm = source.units_mm
    if source.model is not None and units_mm is None:
        diagnostics.append(
            _diagnostic(
                "ACIS_UNIT_UNSET",
                "warning",
                "preserved",
                "The header states no length unit; lengths are read as millimetres.",
                source_id,
            )
        )
    elif units_mm is not None and not math.isclose(units_mm, 1.0, rel_tol=1e-12):
        named = unit_name(units_mm)
        diagnostics.append(
            _diagnostic(
                "ACIS_UNIT_SCALED",
                "info",
                "preserved",
                (
                    "Lengths are converted to millimetres from the unit of the "
                    f"header ({named or f'{units_mm:g} mm'})."
                ),
                source_id,
                {"units_mm": units_mm, "unit": named},
            )
        )
    if "sat.history_opaque" in source.codes:
        diagnostics.append(
            _diagnostic(
                "ACIS_HISTORY_NOT_READ",
                "info",
                "skipped",
                "The history the file stores after its bodies is not read.",
                source_id,
            )
        )

    # Geometry ------------------------------------------------------------------------
    world_bounds: Bounds | None = None
    for body in converted:
        world_bounds = merge_bounds(world_bounds, body.bounds)
    linear_deflection = max(
        diagonal(world_bounds) * options.mesh_linear_deflection_ratio, 1e-6
    )
    shapes_by_key = {body.key: body.shape for body in converted}
    root_product_id = f"product-{name_slug}-{key}"
    root_configuration_id = f"configuration-{name_slug}-{key}"
    ir_body_id = {body.index: f"body-{body.index}-{key}" for body in converted}
    glb_nodes = [
        GlbNode(
            name=body.label,
            parent=None,
            matrix=IDENTITY,
            key=body.key,
            extras={
                "id": ir_body_id[body.index],
                "product": root_product_id,
                "body": ir_body_id[body.index],
            },
        )
        for body in converted
    ]
    body_colours = {
        body.key: body.colour for body in converted if body.colour is not None
    }
    face_colours = {
        body.key: dict(body.face_colours) for body in converted if body.face_colours
    }

    resource_records: list[Any] = []
    representations: list[GeometryRepresentation] = []
    visualizations: list[Visualization] = []
    representation_of_body: dict[int, str] = {}
    glb_result = None
    if converted and options.include_visualization_mesh:
        glb_result = build_glb(
            glb_nodes,
            shapes_by_key,
            linear_deflection=linear_deflection,
            angular_deflection=options.mesh_angular_deflection,
            include_edges=options.mesh_include_edges,
            generator=f"{ADAPTER_NAME} {ADAPTER_VERSION}",
            root_name=stem,
            root_extras={
                "cad3d_ir_acis": {
                    "source_format": SOURCE_FORMAT,
                    "kind": source.kind,
                    "cq_acis_version": cq_acis_version(),
                    "save_format": save_format,
                    "linear_deflection_mm": linear_deflection,
                    "angular_deflection_rad": options.mesh_angular_deflection,
                }
            },
            body_colours=body_colours,
            face_colours=face_colours,
        )
        if glb_result.failed_keys:
            diagnostics.append(
                _diagnostic(
                    "ACIS_MESH_FAILED",
                    "warning",
                    "skipped",
                    (
                        f"{len(glb_result.failed_keys)} converted bodies could not be "
                        "tessellated and are left out of the visualization."
                    ),
                    source_id,
                    {
                        "count": len(glb_result.failed_keys),
                        "bodies": dict(list(glb_result.failed_keys.items())[:20]),
                    },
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
            properties={"cq_acis_version": cq_acis_version()},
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
                        "cq-acis bodies to OCCT through OCCT "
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
    if converted and options.include_brep:
        for position, body in enumerate(converted):
            payload = brep_bytes(body.shape)
            brep_resource = resources.write_chunks(
                id=f"resource-brep-{body.index}-{key}",
                name=f"{body.label} B-Rep",
                uri=f"geometry/{name_slug}-{key}-{position}.brep",
                chunks=_iter_bytes(payload),
                media_type=BREP_MEDIA_TYPE,
                encoding=BREP_ENCODING,
                source=source_ref,
                properties={"cq_acis_version": cq_acis_version(), "frame": "model"},
            )
            resource_records.append(brep_resource)
            representation_id = f"representation-brep-{body.index}-{key}"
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
                        method="cq-acis to OCCT BRepTools ASCII",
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
            representation_of_body[body.index] = representation_id

    # Package objects ---------------------------------------------------------------
    bodies: list[Body] = []
    for body in converted:
        properties: dict[str, Any] = {
            "acis_body_index": body.index,
            "acis_entity_index": body.entity_index,
            "status": body.status,
            "named": body.name is not None,
            "faces": body.face_count,
            "stored_faces": body.stored_faces,
            "missing_faces": body.missing_faces,
            "volume_mm3": body.volume_mm3,
            "area_mm2": body.area_mm2,
            "stored_fits": len(body.approximations),
            "colour": None if body.colour is None else display_hex(body.colour),
            "coloured_faces": len(body.face_colours),
        }
        bodies.append(
            Body(
                id=ir_body_id[body.index],
                name=body.label,
                representation_ids=(
                    [representation_of_body[body.index]]
                    if body.index in representation_of_body
                    else []
                ),
                source=SourceRef(
                    document_id=source_id,
                    source_kind="acis-body",
                    source_id=str(body.entity_index),
                    metadata={"status": body.status},
                ),
                properties=properties,
            )
        )
    product_definitions = [
        ProductDefinition(
            id=root_product_id,
            name=stem,
            kind="part",
            source_document_id=source_id,
            default_configuration_id=root_configuration_id,
            source=source_ref,
        )
    ]
    configurations = [
        Configuration(
            id=root_configuration_id,
            name="Stored bodies",
            product_id=root_product_id,
            body_ids=[ir_body_id[body.index] for body in converted],
            occurrence_ids=[],
            source=source_ref,
        )
    ]

    # Remaining diagnostics ---------------------------------------------------------
    approximations = [item for body in converted for item in body.approximations]
    approximated_curves = sum(
        str(item.get("type", "")).endswith("curve") for item in approximations
    )
    approximated_surfaces = len(approximations) - approximated_curves
    largest_fit = max(
        (float(item.get("fit_tolerance_mm") or 0.0) for item in approximations),
        default=0.0,
    )
    coloured_bodies = sum(body.colour is not None for body in converted)
    coloured_faces = sum(len(body.face_colours) for body in converted)
    # A sheet can lack faces too: every body that is shown is counted.
    incomplete = [body for body in converted if body.missing_faces]
    missing_faces = sum(body.missing_faces for body in incomplete)
    if converted:
        diagnostics.append(
            _diagnostic(
                "ACIS_EXACT_BREP",
                "info",
                "preserved",
                (
                    "Geometry is the B-Rep the model stores, converted to OCCT; "
                    "exact surfaces are kept."
                ),
                source_id,
                {
                    "bodies_converted": len(solids),
                    "bodies_with_stored_fits": sum(not b.exact for b in converted),
                },
            )
        )
        if coloured_bodies or coloured_faces:
            diagnostics.append(
                _diagnostic(
                    "ACIS_COLOURS",
                    "info",
                    "preserved",
                    (
                        f"{coloured_bodies} bodies and {coloured_faces} faces carry "
                        "the colour of their attributes."
                    ),
                    source_id,
                    {"bodies": coloured_bodies, "faces": coloured_faces},
                )
            )
    if approximations:
        diagnostics.append(
            _diagnostic(
                "ACIS_APPROXIMATED_GEOMETRY",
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
    if sheets:
        diagnostics.append(
            _diagnostic(
                "ACIS_BODY_SHEET",
                "info",
                "preserved",
                (
                    f"{len(sheets)} bodies are faces that enclose no volume "
                    "(surfaces) and are shown by their faces."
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
                "ACIS_BODY_FACES_ONLY",
                "warning",
                "approximated",
                (
                    f"{len(faces_only)} of {total} bodies did not close into a solid "
                    "and are shown by the faces that could be built."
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
                "ACIS_FACES_MISSING",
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
    if wires:
        diagnostics.append(
            _diagnostic(
                "ACIS_BODY_WIRE",
                "info",
                "skipped",
                f"{len(wires)} bodies hold no face (wires) and are left out.",
                source_id,
                {"bodies": len(wires), "indices": [body.index for body in wires[:50]]},
            )
        )
    if unsupported:
        diagnostics.append(
            _diagnostic(
                "ACIS_BODY_UNSUPPORTED",
                "warning",
                "skipped",
                (
                    f"{len(unsupported)} of {total} bodies hold geometry that is "
                    "not converted and are left out."
                ),
                source_id,
                {
                    "bodies": len(unsupported),
                    "reasons": dict(
                        Counter(
                            body.reason_key or "unknown" for body in unsupported
                        ).most_common(12)
                    ),
                },
            )
        )
    if failed and not source.kernel_missing:
        diagnostics.append(
            _diagnostic(
                "ACIS_BODY_FAILED",
                "warning",
                "skipped",
                f"{len(failed)} of {total} bodies could not be built and are left out.",
                source_id,
                {
                    "bodies": len(failed),
                    "reasons": dict(
                        Counter(
                            body.reason_key or "unknown" for body in failed
                        ).most_common(12)
                    ),
                    "messages": [body.reason for body in failed[:8]],
                },
            )
        )
    if skipped:
        diagnostics.append(
            _diagnostic(
                "ACIS_TIME_LIMIT",
                "warning",
                "skipped",
                (
                    f"{len(skipped)} of {total} bodies were not converted within the "
                    "time allowed and are left out."
                ),
                source_id,
                {
                    "bodies": len(skipped),
                    "convert_seconds": round(source.convert_seconds, 3),
                },
            )
        )
    if not converted and not blocked:
        diagnostics.append(
            _diagnostic(
                "ACIS_NO_GEOMETRY",
                "error",
                "unresolved",
                "No body of the model yielded a displayable shape.",
                source_id,
                {
                    "bodies": total,
                    "wires": len(wires),
                    "skipped": len(skipped),
                    "reasons": dict(classification.unsupported_reasons.most_common(12)),
                },
            )
        )
    if options.strict and not converted:
        if source.read_error is not None:
            reason = "unreadable model"
        elif source.kernel_missing:
            reason = "missing geometry kernel"
        elif total == 0:
            reason = "no body"
        else:
            reason = "no displayable body"
        raise AcisReadError(f"{reason} in ACIS model: {source.path}")

    # Package --------------------------------------------------------------------
    metadata: dict[str, Any] = {
        "adapter": ADAPTER_NAME,
        "adapter_version": ADAPTER_VERSION,
        "cq_acis_version": cq_acis_version(),
        "source_format": SOURCE_FORMAT,
        "kind": source.kind,
        "save_format": save_format,
        "product": source.product,
        "modeler": source.modeler,
        "units_mm": units_mm,
        "version_unverified": source.version_unverified,
    }
    source_document = SourceDocument(
        id=source_id,
        name=source.path.name,
        format=SOURCE_FORMAT,
        version=None if save_format is None else str(save_format),
        uri=source.path.name,
        sha256=source.digest,
        properties={**profile, "units": TARGET_UNIT},
    )
    package = CadPackage(
        format="cad3d-ir",
        version=CURRENT_IR_VERSION,
        id=f"package-{SOURCE_FORMAT}-{key}",
        name=stem,
        units=UnitSystem(length_unit="mm"),
        coordinate_system=CoordinateSystem(),
        source_documents=[source_document],
        product_definitions=product_definitions,
        configurations=configurations,
        occurrences=[],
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

    statistics: dict[str, Any] = {
        "source_byte_length": source.byte_length,
        "source_format": SOURCE_FORMAT,
        "kind": source.kind,
        "save_format": save_format,
        "product": source.product,
        "modeler": source.modeler,
        "units_mm": units_mm,
        "unit_unset": source.model is not None and units_mm is None,
        "version_unverified": source.version_unverified,
        "read_failed": source.read_error is not None,
        "kernel_missing": source.kernel_missing,
        "bodies": total,
        "bodies_shown": len(converted),
        "bodies_converted": len(solids),
        "bodies_sheet": len(sheets),
        "bodies_faces_only": len(faces_only),
        "bodies_wire": len(wires),
        "bodies_unsupported": len(unsupported),
        "bodies_failed": len(failed),
        "bodies_skipped": len(skipped),
        "unsupported_reasons": dict(classification.unsupported_reasons),
        "faces_only_reasons": dict(
            Counter(body.reason_key or "unknown" for body in faces_only)
        ),
        "missing_faces": missing_faces,
        "named_bodies": sum(body.name is not None for body in converted),
        "coloured_bodies": coloured_bodies,
        "coloured_faces": coloured_faces,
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
        "linear_deflection_mm": linear_deflection,
        "read_seconds": round(source.read_seconds, 3),
        "convert_seconds": round(source.convert_seconds, 3),
    }
    return ImportResult(package=package, diagnostics=diagnostics, statistics=statistics)


__all__ = [
    "ACIS_BINARY_SIGNATURE",
    "ADAPTER_NAME",
    "ADAPTER_VERSION",
    "ASM_BINARY_SIGNATURE",
    "BREP_ENCODING",
    "BREP_MEDIA_TYPE",
    "SOURCE_FORMAT",
    "SOURCE_KINDS",
    "SUFFIXES",
    "AcisImporter",
    "AcisLimits",
    "AcisSource",
    "BodyRecord",
    "Classification",
    "Failure",
    "classify",
    "colour_of",
    "cq_acis_version",
    "display_hex",
    "index_colour",
    "linear_colour",
    "map_source",
    "name_of",
    "read_source",
    "rgb_colour",
    "sniff",
    "split_solids",
    "stored_faces",
    "true_colour",
    "unit_name",
]
