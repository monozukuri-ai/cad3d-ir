"""Component placement for SOLIDWORKS assemblies from what the file already stores.

An assembly's ``DisplayLists`` stream keeps one record per component instance,
at every nesting level and in the order of the component tree. A record starts
with the instance path as an MFC string, root first: ``"<name>-<number>@<assembly>"``
for a top-level instance and ``"<sub>-<n>@<assembly>/<name>-<number>@<sub>"``
for one inside a sub-assembly. The path is followed by the instance's
placement in the root assembly's coordinates (a flag byte, the rotation when
the flag is ``1``, the translation in metres and the scale) and, a little
further, by the configuration, the name and the file of the document the
instance refers to.

The face tables are stored in the component's own coordinates and only once
per referenced document and configuration: the first instance that uses them
is followed by the tables, the later ones are not. So without the records all
tables pile up at the origin, and without sharing the tables every repeated
instance is missing. :func:`resolve_layout` assigns each table to the record
before it, lets an instance without tables display those of the first
instance of the same document and configuration, and places every instance
with the placement of its own record.

The component tree (``swXmlContents/COMPINSTANCETREE``, the ``swTransform`` of
each ``swReference``: a row-major 4x4 in metres whose first three rows are the
rotation and whose last row is the translation, applied to row vectors,
``v' = v·R + t``) says the same thing: composing the transforms root first
gives the placement the record stores. The tree is used for what the records
do not say (hidden and suppressed components) and as the placement of a record
whose own placement cannot be read. Placing the tables this way reproduced the
STEP export of a four-valve manifold within a tenth of a millimetre (median
nearest-neighbour distance 0.16 mm over a 418 mm diagonal).

Assemblies saved by SOLIDWORKS 2023 and later keep the tables in
``FaceTessellations`` sections instead, one per referenced part, and sldkit
returns the directory of occurrences as ``mesh.instances`` (``path`` root
first, ``tables_from`` naming the owner whose tables an occurrence displays).
A top-level occurrence is placed with its component's ``swTransform``; a
nested one composes the sub-assembly's transform with the child
``swReference`` transforms that ``swXmlContents/COMPINSTANCETREE`` lists under
the sub-assembly's ``swModel``, root first.

A component can be in the assembly without any table to display: a hidden or
suppressed one, a part that has no bodies, or any component of an assembly
that was saved without the tessellation of its components. Such a component
stays in the layout, without tables, where the component tree places it. The
tree also tells the parts with nothing to display (a model SOLIDWORKS has had
loaded, with no bounding box or one without volume) from the components whose
display data the file does not hold (:meth:`ComponentTree.nothing_to_display`).
"""

from __future__ import annotations

import bisect
import re
import struct
from collections import Counter
from dataclasses import dataclass, field
from math import isfinite
from typing import Any
from xml.etree import ElementTree

import sldkit

from cad3d_ir_sldprt.display import ColorRGBA, color_key

Matrix4 = tuple[
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
]

_ASSEMBLY_HEADER = b"uoTempAssemblySHDData_c"
_MFC_STRING = re.compile(rb"\xff\xfe\xff")
_INSTANCE_RE = re.compile(r"^(?P<name>.+)-(?P<number>[0-9]+)$")
_COMPONENT_TREE_PATH = "swXmlContents/COMPINSTANCETREE"
# Older containers store the same XML deflated under this name.
_COMPONENT_TREE_PATHS = frozenset(
    {_COMPONENT_TREE_PATH, f"{_COMPONENT_TREE_PATH}__ZLB"}
)
_MAX_COMPONENT_TREE_BYTES = 64 * 1024 * 1024
# A record names its document within the first strings after its path.
_RECORD_HEADER_STRINGS = 8
_RECORD_HEADER_BYTES = 4096
_DEFINITION_SUFFIXES = (".sldprt", ".sldasm")
_DOCUMENT_KINDS = {"PART": "part", "ASSEMBLY": "assembly"}
_ROTATION_TOLERANCE = 1e-6
_MAX_TRANSLATION_M = 1.0e6
IDENTITY: Matrix4 = (
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 1.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
)
_IDENTITY_ROTATION = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
# A bounding box thinner than this (mm) in any direction encloses no volume.
_FLAT_EXTENT_MM = 1e-6


@dataclass(frozen=True, slots=True)
class InstanceRecord:
    """One ``uoTempPartTessData_c`` record found in a display stream."""

    stream_index: int
    offset: int
    path: str
    name: str
    number: int
    nested: bool
    #: Display name when ``<name>-<number>`` alone is ambiguous (nested occurrences).
    label: str | None = None
    #: The occurrence chain from the root assembly down to this instance.
    chain: tuple[tuple[str, int], ...] = ()
    #: The placement the record stores (root assembly coordinates, mm), if readable.
    matrix: Matrix4 | None = None
    #: What the instance is an instance of: the file and configuration a
    #: ``DisplayLists`` record names, the owner of the tables in a
    #: ``FaceTessellations`` directory, or the model of the component tree.
    #: Instances with the same definition are the same component.
    definition: tuple[str, str | None] | None = None
    #: ``"part"`` or ``"assembly"`` by the referenced file, when the record names one.
    kind: str | None = None
    #: The stream the record was read from when that is not a display stream
    #: (a component known from the component tree only).
    source_path: str | None = None


@dataclass(slots=True)
class PlacedInstance:
    """A component instance with the face tables assigned to it."""

    record: InstanceRecord
    part_indices: list[int] = field(default_factory=list)
    matrix: Matrix4 = IDENTITY
    component: Any | None = None
    placed: bool = False
    hidden: bool = False
    suppressed: bool = False
    #: The tables are those of another instance of the same document
    #: (a repeated component): they are drawn again, never left "unplaced".
    shared: bool = False

    @property
    def label(self) -> str:
        return self.record.label or f"{self.record.name}-{self.record.number}"


@dataclass(slots=True)
class AssemblyLayout:
    """The result of joining display tables to component transforms."""

    assembly_name: str | None
    instances: list[PlacedInstance]
    unassigned_parts: list[int]
    components: int
    nested_records: int
    #: ``"display_lists"`` (instance records in the stream),
    #: ``"face_tessellations"`` (the directory of a SOLIDWORKS 2023+ assembly) or
    #: ``"component_tree"`` (an assembly saved without display data: the
    #: components of the tree, none of them with tables).
    source: str = "display_lists"
    #: Nested occurrences placed through the component tree.
    nested_placed: int = 0
    #: Occurrences whose saved name matched no component and that were placed
    #: by their position in the component tree instead.
    order_placed: int = 0
    #: Placed instances that display the tables of an earlier instance of the
    #: same document (repeated components of a ``DisplayLists`` assembly).
    repeated_placed: int = 0
    #: Active components (neither hidden nor suppressed) without any tables to
    #: display: the assembly holds no display data for them.
    records_without_tables: int = 0
    #: Active components without tables that have nothing to display either:
    #: the component tree records them as loaded and gives them no bounding
    #: box, or one without volume (a part of sketches or reference geometry).
    #: They are not counted in ``records_without_tables``.
    components_without_bodies: int = 0

    @property
    def placed_instances(self) -> list[PlacedInstance]:
        """Instances that are drawn where the assembly places them."""
        return [item for item in self.instances if item.placed and item.part_indices]

    @property
    def unplaced_parts(self) -> list[int]:
        """Face tables left in stored coordinates: unassigned, nested or unknown."""
        parts = set(self.unassigned_parts)
        for item in self.instances:
            if (
                not item.placed
                and not item.hidden
                and not item.suppressed
                and not item.shared
            ):
                parts.update(item.part_indices)
        return sorted(parts)


@dataclass(frozen=True, slots=True)
class NestedComponent:
    """One ``swReference`` under a sub-assembly's ``swModel`` (``COMPINSTANCETREE``)."""

    model_ref: str | None
    tokens: tuple[str, ...]
    hidden: bool
    suppressed: bool


@dataclass(frozen=True, slots=True)
class TreeLeaf:
    """One part occurrence of the component tree in pre-order, placed root first."""

    label: str
    name: str
    number: int
    depth: int
    matrix: Matrix4 | None
    hidden: bool
    suppressed: bool
    #: ``"part"`` or ``"assembly"`` by the document the occurrence refers to.
    kind: str | None = None
    #: The id of the model the occurrence refers to: one document in one
    #: configuration. Occurrences with the same model are the same component.
    model: str | None = None
    #: The tree keeps a modification stamp for the occurrence's model:
    #: SOLIDWORKS has had the component loaded. A component it never loaded
    #: (a suppressed one, usually) has none.
    loaded: bool = False
    #: The model's bounding box in its own coordinates (mm): minimum corner,
    #: then maximum corner. ``None`` when the tree gives the model no box.
    bounds: tuple[float, float, float, float, float, float] | None = None

    @property
    def has_volume(self) -> bool:
        """Whether the bounding box encloses a volume."""
        if self.bounds is None:
            return False
        return all(
            self.bounds[axis + 3] - self.bounds[axis] > _FLAT_EXTENT_MM
            for axis in range(3)
        )


@dataclass(slots=True)
class ComponentTree:
    """``swXmlContents/COMPINSTANCETREE``: reference index and pre-order leaves."""

    references: dict[tuple[str, str, int], NestedComponent] = field(
        default_factory=dict
    )
    leaves: list[TreeLeaf] = field(default_factory=list)

    @property
    def component_bounds(self) -> bool:
        """Whether the tree records bounding boxes for its components.

        Releases differ: some write a box for every loaded model, others for
        the root assembly only. Only where components have boxes does a
        missing one say anything about a component.
        """
        return any(leaf.bounds is not None for leaf in self.leaves)

    def nothing_to_display(self, leaf: TreeLeaf) -> bool:
        """Whether a component without display tables has no geometry at all.

        True when SOLIDWORKS has had the component loaded and, in a tree
        that records bounding boxes, gave it none or one without volume: a
        part that holds sketches or reference geometry only. Anything else
        is left undecided (``False``): the component may well have bodies
        whose display data the assembly does not hold.
        """
        return self.component_bounds and leaf.loaded and not leaf.has_volume


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xml_flag(value: str | None) -> bool:
    return str(value or "").strip().upper() in {"YES", "1", "TRUE"}


def _model_bounds(
    value: str | None,
) -> tuple[float, float, float, float, float, float] | None:
    """A model's ``swBoundingBox`` (two corners in metres) in millimetres."""
    tokens = (value or "").split()
    if len(tokens) != 6:
        return None
    try:
        numbers = [float(token) * 1000.0 for token in tokens]
    except ValueError:
        return None
    if not all(isfinite(number) for number in numbers):
        return None
    low = [min(numbers[axis], numbers[axis + 3]) for axis in range(3)]
    high = [max(numbers[axis], numbers[axis + 3]) for axis in range(3)]
    return (low[0], low[1], low[2], high[0], high[1], high[2])


def parse_component_tree(data: bytes) -> ComponentTree:
    """Read the component tree XML.

    ``references`` indexes every ``swReference`` by ``(parent swModel id,
    name, number)``: the root assembly's references are there too, but sldkit
    already exposes them as components, so the index serves the nested
    levels, where the parent is the sub-assembly's ``swModel`` reached through
    ``swModelRef``. ``leaves`` lists the part occurrences in pre-order from the
    root model (the ``swModel`` of the header's first ``swFile``) with their
    composed placement, which is the order the ``FaceTessellations`` directory
    follows. A leaf also says whether SOLIDWORKS has had its model loaded and
    gives the model's bounding box where the tree records one.
    """
    tree = ComponentTree()
    if not data or len(data) > _MAX_COMPONENT_TREE_BYTES:
        return tree
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return tree
    models: dict[str, Any] = {}
    for model in root.iter():
        if _local_name(model.tag) != "swModel":
            continue
        model_id = model.get("id")
        if model_id is None:
            continue
        models.setdefault(model_id, model)
        for reference in model:
            if _local_name(reference.tag) != "swReference":
                continue
            name = reference.get("swName")
            number = reference.get("swReferenceNumber") or ""
            if not name or not number.isdigit():
                continue
            tree.references.setdefault(
                (model_id, name, int(number)),
                NestedComponent(
                    model_ref=reference.get("swModelRef"),
                    tokens=tuple((reference.get("swTransform") or "").split()),
                    hidden=_xml_flag(reference.get("swHidden")),
                    suppressed=_xml_flag(reference.get("swSuppressed")),
                ),
            )

    def has_references(model: Any) -> bool:
        return any(_local_name(child.tag) == "swReference" for child in model)

    first_file: str | None = None
    document_kinds: dict[str, str] = {}
    for node in root.iter():
        if _local_name(node.tag) != "swFile":
            continue
        file_id = node.get("id")
        if first_file is None:
            first_file = file_id
        kind = _DOCUMENT_KINDS.get((node.get("swDocType") or "").upper())
        if file_id is not None and kind is not None:
            document_kinds.setdefault(file_id, kind)
    root_model = next(
        (
            model
            for model in models.values()
            if first_file is not None
            and model.get("swFileRef") == first_file
            and has_references(model)
        ),
        None,
    )
    if root_model is None:
        root_model = next(
            (model for model in models.values() if has_references(model)), None
        )
    if root_model is None:
        return tree

    def walk(
        model: Any,
        prefix: str,
        depth: int,
        matrix: Matrix4 | None,
        hidden: bool,
        suppressed: bool,
        visited: frozenset[str],
    ) -> None:
        for reference in model:
            if _local_name(reference.tag) != "swReference":
                continue
            name = reference.get("swName")
            number = reference.get("swReferenceNumber") or ""
            if not name or not number.isdigit():
                continue
            own = transform_from_tokens((reference.get("swTransform") or "").split())
            composed = None if matrix is None or own is None else multiply(matrix, own)
            label = f"{prefix}{name}-{int(number)}"
            flags = (
                hidden or _xml_flag(reference.get("swHidden")),
                suppressed or _xml_flag(reference.get("swSuppressed")),
            )
            child_id = reference.get("swModelRef")
            child = models.get(child_id or "")
            if child is not None and child_id not in visited and has_references(child):
                walk(
                    child,
                    label + "/",
                    depth + 1,
                    composed,
                    flags[0],
                    flags[1],
                    visited | {child_id or ""},
                )
            else:
                tree.leaves.append(
                    TreeLeaf(
                        label=label,
                        name=name,
                        number=int(number),
                        depth=depth,
                        matrix=composed,
                        hidden=flags[0],
                        suppressed=flags[1],
                        kind=(
                            None
                            if child is None
                            else document_kinds.get(child.get("swFileRef") or "")
                        ),
                        model=None if child is None else child_id,
                        loaded=(
                            child is not None
                            and child.get("swLastModifiedStamp") is not None
                        ),
                        bounds=(
                            None
                            if child is None
                            else _model_bounds(child.get("swBoundingBox"))
                        ),
                    )
                )

    walk(
        root_model,
        "",
        0,
        IDENTITY,
        False,
        False,
        frozenset({root_model.get("id") or ""}),
    )
    return tree


def component_tree(path: Any, *, limit_profile: str) -> ComponentTree:
    """Read ``swXmlContents/COMPINSTANCETREE`` from the document."""
    try:
        inventory = sldkit.inspect_file(path, profile=limit_profile)
    except sldkit.SldkitError:
        return ComponentTree()
    entries = getattr(getattr(inventory, "inventory", None), "entries", None)
    if entries is None:
        entries = getattr(inventory, "entries", []) or []
    for entry in entries:
        entry_path = str(getattr(entry, "path", "") or "").lstrip("/")
        if entry_path not in _COMPONENT_TREE_PATHS:
            continue
        try:
            extracted = sldkit.extract_file(
                path, entry.id, mode="decoded", profile=limit_profile
            )
        except sldkit.SldkitError:
            continue
        data = extracted.data
        if data:
            return parse_component_tree(bytes(data))
    return ComponentTree()


def _string_spans(data: bytes) -> list[tuple[int, int, str]]:
    """``(start, end, text)`` of every MFC ``CString`` stored as UTF-16."""
    out: list[tuple[int, int, str]] = []
    for match in _MFC_STRING.finditer(data):
        cursor = match.end()
        if cursor >= len(data):
            continue
        length = data[cursor]
        if length == 0xFF:
            if cursor + 3 > len(data):
                continue
            length = struct.unpack_from("<H", data, cursor + 1)[0]
            cursor += 3
        else:
            cursor += 1
        if length == 0 or cursor + 2 * length > len(data):
            continue
        try:
            text = data[cursor : cursor + 2 * length].decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        if any(ord(char) < 0x20 for char in text):
            continue
        out.append((match.start(), cursor + 2 * length, text))
    return out


def mfc_strings(data: bytes) -> list[tuple[int, str]]:
    """Return ``(offset, text)`` for every MFC ``CString`` stored as UTF-16."""
    return [(start, text) for start, _end, text in _string_spans(data)]


def _parse_path(
    text: str,
) -> tuple[tuple[tuple[str, int], ...], str, bool] | None:
    """Split an instance path into its occurrence chain and the root's name.

    ``"Sub-1@Top/Bolt-2@Sub"`` gives ``((("Sub", 1), ("Bolt", 2)), "Top", False)``:
    every ``/`` segment is ``<name>-<number>@<owning document>``, root first.
    A single segment with more than one ``@`` (``"Bolt-2@Sub-1@Top"``) is read
    leaf first as before and flagged: its chain holds the leaf only.
    """
    if "@" not in text:
        return None
    segments = text.split("/")
    chain: list[tuple[str, int]] = []
    owner = ""
    for index, segment in enumerate(segments):
        head, separator, parent = segment.rpartition("@")
        if not separator or not parent:
            return None
        if "@" in head:
            if len(segments) != 1:
                return None
            match = _INSTANCE_RE.match(head.partition("@")[0])
            if match is None:
                return None
            return ((match.group("name"), int(match.group("number"))),), parent, True
        match = _INSTANCE_RE.match(head)
        if match is None:
            return None
        chain.append((match.group("name"), int(match.group("number"))))
        if index == 0:
            owner = parent
    return tuple(chain), owner, False


def _record_placement(data: bytes, cursor: int) -> Matrix4 | None:
    """The placement stored right after a record's path string.

    One byte says whether a rotation follows: ``1`` is nine doubles (the
    rotation, written for row vectors like ``swTransform``), ``0`` none. Then
    come three doubles of translation in metres and the scale. The placement
    maps the component's own coordinates into the root assembly's, whatever
    the nesting depth. Anything else (another flag, a scale other than one, a
    matrix that is not a rotation or a reflection) is not read as a placement.
    """
    if cursor >= len(data):
        return None
    flag = data[cursor]
    if flag == 1:
        count = 13
    elif flag == 0:
        count = 4
    else:
        return None
    if cursor + 1 + 8 * count > len(data):
        return None
    values = struct.unpack_from(f"<{count}d", data, cursor + 1)
    if not all(isfinite(value) for value in values) or values[-1] != 1.0:
        return None
    translation = values[-4:-1]
    if any(abs(value) > _MAX_TRANSLATION_M for value in translation):
        return None
    if flag == 0:
        rows: tuple[tuple[float, ...], ...] = _IDENTITY_ROTATION
    else:
        rows = (values[0:3], values[3:6], values[6:9])
        for first in range(3):
            for second in range(first, 3):
                dot = sum(rows[first][k] * rows[second][k] for k in range(3))
                expected = 1.0 if first == second else 0.0
                if abs(dot - expected) > _ROTATION_TOLERANCE:
                    return None
    return (
        (rows[0][0], rows[1][0], rows[2][0], translation[0] * 1000.0),
        (rows[0][1], rows[1][1], rows[2][1], translation[1] * 1000.0),
        (rows[0][2], rows[1][2], rows[2][2], translation[2] * 1000.0),
        (0.0, 0.0, 0.0, 1.0),
    )


def _record_definition(
    spans: list[tuple[int, int, str]], index: int, limit: int
) -> tuple[tuple[str, str | None], str] | None:
    """The document a record refers to: ``((file, configuration), kind)``.

    The record's header lists the configuration, the name and the file of the
    referenced document, in that order, shortly after the path.
    """
    header: list[str] = []
    for start, _end, text in spans[index + 1 : index + 1 + _RECORD_HEADER_STRINGS]:
        if start >= limit:
            break
        header.append(text)
    for position, text in enumerate(header):
        folded = text.casefold()
        if folded.endswith(_DEFINITION_SUFFIXES):
            configuration = header[position - 2] if position >= 2 else None
            kind = "assembly" if folded.endswith(".sldasm") else "part"
            return (folded, configuration), kind
    return None


def _candidate_records(
    data: bytes, *, stream_index: int
) -> tuple[list[tuple[InstanceRecord, str]], str | None]:
    """Every string that reads as an instance path, with the root name it gives.

    Returns the records paired with the name of the document their first
    segment belongs to, and the most common of those names: the assembly's own.
    """
    spans = _string_spans(data)
    parsed: list[tuple[int, tuple[tuple[tuple[str, int], ...], str, bool]]] = []
    owners: Counter[str] = Counter()
    for index, (_start, _end, text) in enumerate(spans):
        path = _parse_path(text)
        if path is None:
            continue
        parsed.append((index, path))
        owners[path[1]] += 1
    records: list[tuple[InstanceRecord, str]] = []
    for position, (index, (chain, owner, legacy)) in enumerate(parsed):
        start, end, text = spans[index]
        following = (
            spans[parsed[position + 1][0]][0]
            if position + 1 < len(parsed)
            else len(data)
        )
        definition = _record_definition(
            spans, index, min(following, end + _RECORD_HEADER_BYTES)
        )
        nested = legacy or len(chain) > 1
        records.append(
            (
                InstanceRecord(
                    stream_index=stream_index,
                    offset=start,
                    path=text,
                    name=chain[-1][0],
                    number=chain[-1][1],
                    nested=nested,
                    label=(
                        "/".join(f"{name}-{number}" for name, number in chain)
                        if len(chain) > 1
                        else None
                    ),
                    chain=() if legacy else chain,
                    matrix=_record_placement(data, end),
                    definition=None if definition is None else definition[0],
                    kind=None if definition is None else definition[1],
                ),
                owner,
            )
        )
    name = owners.most_common(1)[0][0] if owners else None
    return records, name


def display_records(
    data: bytes, *, stream_index: int = 0
) -> tuple[str | None, list[InstanceRecord]]:
    """The assembly's name and its instance records, in stream order.

    The name is the document the top-level instances belong to (the owner of
    the first path segment that most records share); strings that look like a
    path but belong elsewhere are left out. Without any record the name is the
    first string after the assembly's display header.
    """
    records, name = _candidate_records(data, stream_index=stream_index)
    if name is None:
        return _header_name(data), []
    return name, [record for record, owner in records if owner == name]


def _header_name(data: bytes) -> str | None:
    at = data.find(_ASSEMBLY_HEADER)
    if at < 0:
        return None
    for offset, text in mfc_strings(data[at : at + 4096]):
        if offset > 0:
            return text
    return None


def assembly_name(data: bytes) -> str | None:
    """The assembly's own name, as its instance records give it.

    Some versions write the name right after the display header and others
    start with the first instance record, so the name is taken from the
    records (``<name>-<number>@<assembly>``) and from the header only when the
    stream holds none.
    """
    return display_records(data)[0]


def instance_records(
    data: bytes, name: str | None, *, stream_index: int = 0
) -> list[InstanceRecord]:
    """Find the component instance records of ``name`` in one stream.

    ``name`` is the assembly the top-level instances belong to; ``None`` keeps
    every string that reads as an instance path.
    """
    records, _ = _candidate_records(data, stream_index=stream_index)
    return [
        record
        for record, owner in records
        if (owner == name if name is not None else bool(owner))
    ]


def transform_from_tokens(tokens: Any) -> Matrix4 | None:
    """Convert sldkit's sixteen ``swTransform`` tokens to a cad3d-ir matrix in mm.

    The tokens are a row-major 4x4 for row vectors in metres. cad3d-ir applies
    matrices to column vectors in package millimetres, so the rotation block is
    transposed and the translation (last token row) moves to the last column.
    """
    try:
        values = [float(token) for token in tokens]
    except (TypeError, ValueError):
        return None
    if len(values) != 16 or any(value != value for value in values):
        return None
    rows = [values[0:4], values[4:8], values[8:12], values[12:16]]
    rotation = [[rows[column][row] for column in range(3)] for row in range(3)]
    translation = [rows[3][axis] * 1000.0 for axis in range(3)]
    return (
        (rotation[0][0], rotation[0][1], rotation[0][2], translation[0]),
        (rotation[1][0], rotation[1][1], rotation[1][2], translation[1]),
        (rotation[2][0], rotation[2][1], rotation[2][2], translation[2]),
        (0.0, 0.0, 0.0, 1.0),
    )


def multiply(left: Matrix4, right: Matrix4) -> Matrix4:
    """``left · right`` for column-vector matrices: ``right`` is applied first."""
    rows = tuple(
        tuple(sum(left[i][k] * right[k][j] for k in range(4)) for j in range(4))
        for i in range(4)
    )
    return rows  # type: ignore[return-value]


def _flag(value: Any) -> bool:
    inner = getattr(value, "value", value)
    return bool(inner) if isinstance(inner, bool) else False


def _occurrence(segment: str) -> tuple[str, int] | None:
    """``<name>-<number>`` of one ``<name>-<number>@<parent>`` path segment."""
    head = segment.rsplit("@", 1)[0] if "@" in segment else segment
    match = _INSTANCE_RE.match(head)
    if match is None:
        return None
    return match.group("name"), int(match.group("number"))


def _component_index(document: Any | None) -> dict[tuple[str, int], Any]:
    index: dict[tuple[str, int], Any] = {}
    if document is None:
        return index
    for configuration in getattr(document, "configurations", ()):
        for component in getattr(configuration, "components", ()):
            name = getattr(getattr(component, "instance_name", None), "value", None)
            number = getattr(getattr(component, "instance_number", None), "value", None)
            if (
                isinstance(name, str)
                and isinstance(number, int)
                and (name, number) not in index
            ):
                index[(name, number)] = component
    return index


def resolve_layout(
    path: Any,
    display: Any,
    document: Any | None,
    *,
    limit_profile: str,
) -> AssemblyLayout:
    """Join the display tables of an assembly to its component placements.

    For a ``DisplayLists`` assembly every instance record becomes an instance
    when it has tables to display: its own (the tables that follow it) or
    those of the first instance of the same document and configuration. The
    instance is placed with the placement stored in its record; a record
    without a readable placement falls back to the component tree (the
    ``swTransform`` chain of its path). Hidden and suppressed states come from
    the component tree, which is the only place that records them. A part
    without any tables to display stays in the layout too, without tables.
    """
    mesh = display.mesh
    if getattr(mesh, "instances", None):
        return resolve_face_tessellation_layout(
            path, display, document, limit_profile=limit_profile
        )
    components = _component_index(document)
    tree: ComponentTree | None = None
    leaves: dict[str, TreeLeaf] = {}

    def tree_leaf(record: InstanceRecord) -> TreeLeaf | None:
        nonlocal tree
        if not record.chain:
            return None
        if tree is None:
            tree = component_tree(path, limit_profile=limit_profile)
            for leaf in tree.leaves:
                leaves.setdefault(leaf.label, leaf)
        return leaves.get("/".join(f"{name}-{number}" for name, number in record.chain))

    instances: list[PlacedInstance] = []
    unassigned: list[int] = []
    nested_records = 0
    nested_placed = 0
    repeated_placed = 0
    records_without_tables = 0
    components_without_bodies = 0
    name: str | None = None
    for stream_index, stream in enumerate(mesh.streams):
        data = sldkit.extract_file(
            path, stream.entry_id, mode="decoded", profile=limit_profile
        ).data
        if data is None:
            continue
        stream_name, records = display_records(bytes(data), stream_index=stream_index)
        if name is None:
            name = stream_name
        offsets = [record.offset for record in records]
        tables: dict[int, list[int]] = {}
        for part_index, part in enumerate(mesh.parts):
            if part.stream_index != stream_index:
                continue
            slot = bisect.bisect_right(offsets, part.table_offset) - 1
            if slot < 0:
                unassigned.append(part_index)
                continue
            tables.setdefault(slot, []).append(part_index)
        # The first instance of a document and configuration carries its tables;
        # the later instances of the same definition display them too.
        owners: dict[tuple[str, str | None], int] = {}
        for slot, record in enumerate(records):
            if slot in tables and record.definition is not None:
                owners.setdefault(record.definition, slot)
        for slot, record in enumerate(records):
            part_indices = tables.get(slot)
            shared = False
            if part_indices is None and record.definition is not None:
                owner = owners.get(record.definition)
                if owner is not None:
                    part_indices = tables[owner]
                    shared = True
            top_level = len(record.chain) == 1 and not record.nested
            component = (
                components.get((record.name, record.number)) if top_level else None
            )
            leaf = tree_leaf(record)
            if leaf is not None:
                hidden, suppressed = leaf.hidden, leaf.suppressed
            else:
                hidden = _flag(getattr(component, "is_hidden", None))
                suppressed = _flag(getattr(component, "is_suppressed", None))
            matrix = record.matrix
            if matrix is None and leaf is not None:
                matrix = leaf.matrix
            if matrix is None and component is not None:
                matrix = transform_from_tokens(
                    getattr(getattr(component, "raw_transform", None), "value", None)
                )
            if not part_indices:
                # A sub-assembly, a marker of the feature tree, or a part none
                # of whose instances has tables. The part stays in the layout,
                # without tables; an active one is counted, apart from the
                # ones the component tree shows to have nothing to display.
                if record.kind == "part":
                    instances.append(
                        PlacedInstance(
                            record=record,
                            matrix=IDENTITY if matrix is None else matrix,
                            component=component,
                            placed=matrix is not None,
                            hidden=hidden,
                            suppressed=suppressed,
                        )
                    )
                    if hidden or suppressed:
                        pass
                    elif (
                        leaf is not None
                        and tree is not None
                        and tree.nothing_to_display(leaf)
                    ):
                        components_without_bodies += 1
                    else:
                        records_without_tables += 1
                continue
            instance = PlacedInstance(
                record=record,
                part_indices=list(part_indices),
                component=component,
                hidden=hidden,
                suppressed=suppressed,
                shared=shared,
            )
            if matrix is not None:
                instance.matrix = matrix
                instance.placed = True
                if record.nested:
                    nested_placed += 1
                if shared:
                    repeated_placed += 1
            elif record.nested:
                nested_records += 1
            instances.append(instance)
    return AssemblyLayout(
        assembly_name=name,
        instances=instances,
        unassigned_parts=unassigned,
        components=len(components),
        nested_records=nested_records,
        nested_placed=nested_placed,
        repeated_placed=repeated_placed,
        records_without_tables=records_without_tables,
        components_without_bodies=components_without_bodies,
    )


def resolve_face_tessellation_layout(
    path: Any,
    display: Any,
    document: Any | None,
    *,
    limit_profile: str,
) -> AssemblyLayout:
    """Place the occurrences of a ``FaceTessellations`` assembly (SOLIDWORKS 2023+).

    Every occurrence with tables (its own section or a repeated owner's) becomes
    an instance. Top-level occurrences take their component's ``swTransform``;
    nested ones compose it with the child references of the sub-assembly's
    ``swModel`` in ``COMPINSTANCETREE``. An occurrence whose chain is incomplete
    keeps its tables at the stored coordinates and is counted as nested.

    The directory keeps the occurrence names from the time the tessellation
    was saved, so after components were renamed no name matches. When the
    directory lists exactly the component tree's part occurrences in order
    (same count, instance numbers and nesting depth pairwise), the unmatched
    occurrences take the placement of their position in that order and are
    counted in ``order_placed``.
    """
    mesh = display.mesh
    components = _component_index(document)
    occurrences = list(mesh.instances)
    parts_by_owner: dict[int, list[int]] = {}
    unassigned: list[int] = []
    for part_index, part in enumerate(mesh.parts):
        owner = getattr(part, "instance_index", None)
        if owner is None:
            unassigned.append(part_index)
        else:
            parts_by_owner.setdefault(int(owner), []).append(part_index)
    tree: ComponentTree | None = None

    def loaded_tree() -> ComponentTree:
        nonlocal tree
        if tree is None:
            tree = component_tree(path, limit_profile=limit_profile)
        return tree

    leaves_by_label: dict[str, TreeLeaf] | None = None

    def tree_leaf(label: str) -> TreeLeaf | None:
        nonlocal leaves_by_label
        if leaves_by_label is None:
            leaves_by_label = {}
            for leaf in loaded_tree().leaves:
                leaves_by_label.setdefault(leaf.label, leaf)
        return leaves_by_label.get(label)

    instances: list[PlacedInstance] = []
    unmatched: list[tuple[int, PlacedInstance]] = []
    nested_records = 0
    nested_placed = 0
    records_without_tables = 0
    components_without_bodies = 0
    name: str | None = None
    for index, occurrence in enumerate(occurrences):
        occurrence_path = str(occurrence.path)
        segments = occurrence_path.split("/")
        if name is None and "@" in segments[0]:
            name = segments[0].rsplit("@", 1)[1]
        source = getattr(occurrence, "tables_from", None)
        part_indices = [] if source is None else parts_by_owner.get(int(source), [])
        if not part_indices:
            # The directory also lists entries that are not components
            # (folders, patterns), so an occurrence without tables stays in
            # the layout only when the component tree knows it: without
            # tables, where the tree places it.
            label = "/".join(segment.rsplit("@", 1)[0] for segment in segments)
            known = tree_leaf(label)
            if known is None:
                continue
            instances.append(_tree_instance(known, index, path=occurrence_path))
            if not (known.hidden or known.suppressed):
                if loaded_tree().nothing_to_display(known):
                    components_without_bodies += 1
                else:
                    records_without_tables += 1
            continue
        nested = len(segments) > 1
        leaf = _occurrence(segments[-1]) or (
            str(occurrence.name),
            int(occurrence.number or 0),
        )
        owner_stream = getattr(occurrences[int(source)], "stream_index", None)
        record = InstanceRecord(
            stream_index=int(owner_stream or 0),
            offset=index,
            path=occurrence_path,
            name=leaf[0],
            number=leaf[1],
            nested=nested,
            label=(
                "/".join(segment.rsplit("@", 1)[0] for segment in segments)
                if nested
                else None
            ),
            # Occurrences that display the tables of the same owner are the
            # same component.
            definition=(f"tables:{int(source)}", None),
        )
        instance = PlacedInstance(record=record, part_indices=list(part_indices))
        top = _occurrence(segments[0])
        component = components.get(top) if top is not None else None
        instance.component = component
        if component is None:
            unmatched.append((index, instance))
            instances.append(instance)
            continue
        instance.hidden = _flag(getattr(component, "is_hidden", None))
        instance.suppressed = _flag(getattr(component, "is_suppressed", None))
        matrix = transform_from_tokens(
            getattr(getattr(component, "raw_transform", None), "value", None)
        )
        if nested and matrix is not None:
            nested_index = loaded_tree().references
            model_ref = getattr(component, "source_model_ref", None)
            for segment in segments[1:]:
                child = _occurrence(segment)
                found = (
                    nested_index.get((str(model_ref), child[0], child[1]))
                    if child is not None and model_ref is not None
                    else None
                )
                child_matrix = (
                    None if found is None else transform_from_tokens(found.tokens)
                )
                if found is None or child_matrix is None:
                    matrix = None
                    break
                matrix = multiply(matrix, child_matrix)
                instance.hidden = instance.hidden or found.hidden
                instance.suppressed = instance.suppressed or found.suppressed
                model_ref = found.model_ref
            if matrix is None:
                nested_records += 1
        if matrix is not None:
            instance.matrix = matrix
            instance.placed = True
            if nested:
                nested_placed += 1
        instances.append(instance)

    order_placed = 0
    if unmatched:
        leaves = loaded_tree().leaves
        aligned = len(leaves) == len(occurrences) and all(
            leaf.number == int(occurrence.number or -1)
            and leaf.depth == str(occurrence.path).count("/")
            for leaf, occurrence in zip(leaves, occurrences, strict=False)
        )
        for index, instance in unmatched:
            leaf = leaves[index] if aligned else None
            if leaf is None or leaf.matrix is None:
                if instance.record.nested:
                    nested_records += 1
                continue
            instance.matrix = leaf.matrix
            instance.placed = True
            instance.hidden = leaf.hidden
            instance.suppressed = leaf.suppressed
            order_placed += 1
            if instance.record.nested:
                nested_placed += 1
    return AssemblyLayout(
        assembly_name=name,
        instances=instances,
        unassigned_parts=unassigned,
        components=len(components),
        nested_records=nested_records,
        source="face_tessellations",
        nested_placed=nested_placed,
        order_placed=order_placed,
        records_without_tables=records_without_tables,
        components_without_bodies=components_without_bodies,
    )


def _tree_instance(
    leaf: TreeLeaf, index: int, *, path: str | None = None
) -> PlacedInstance:
    """A component the component tree knows and no display table belongs to."""
    nested = leaf.depth > 0
    return PlacedInstance(
        record=InstanceRecord(
            stream_index=0,
            offset=index,
            path=leaf.label if path is None else path,
            name=leaf.name,
            number=leaf.number,
            nested=nested,
            label=leaf.label if nested else None,
            definition=None if leaf.model is None else (f"model:{leaf.model}", None),
            kind=leaf.kind,
            source_path=_COMPONENT_TREE_PATH,
        ),
        matrix=IDENTITY if leaf.matrix is None else leaf.matrix,
        placed=leaf.matrix is not None,
        hidden=leaf.hidden,
        suppressed=leaf.suppressed,
    )


def resolve_tree_layout(
    path: Any, document: Any | None, *, limit_profile: str
) -> AssemblyLayout | None:
    """The components of an assembly whose file holds no display data.

    Such a file has the component tree and not a single table. Every
    occurrence of the tree becomes an instance without tables at the
    placement the tree gives it, so the package still says what the assembly
    consists of. ``None`` when the file has no component tree either.
    """
    tree = component_tree(path, limit_profile=limit_profile)
    if not tree.leaves:
        return None
    instances: list[PlacedInstance] = []
    records_without_tables = 0
    components_without_bodies = 0
    for index, leaf in enumerate(tree.leaves):
        instances.append(_tree_instance(leaf, index))
        if leaf.hidden or leaf.suppressed:
            continue
        if tree.nothing_to_display(leaf):
            components_without_bodies += 1
        else:
            records_without_tables += 1
    return AssemblyLayout(
        assembly_name=None,
        instances=instances,
        unassigned_parts=[],
        components=len(_component_index(document)),
        nested_records=0,
        source="component_tree",
        records_without_tables=records_without_tables,
        components_without_bodies=components_without_bodies,
    )


def instance_colors(mesh: Any, instance: PlacedInstance) -> dict[ColorRGBA | None, int]:
    """Count the saved colours of one instance's face tables."""
    counts: dict[ColorRGBA | None, int] = {}
    for index in instance.part_indices:
        key = color_key(mesh.parts[index].color)
        counts[key] = counts.get(key, 0) + 1
    return counts


__all__ = [
    "AssemblyLayout",
    "ComponentTree",
    "IDENTITY",
    "InstanceRecord",
    "Matrix4",
    "NestedComponent",
    "PlacedInstance",
    "TreeLeaf",
    "assembly_name",
    "component_tree",
    "display_records",
    "instance_colors",
    "instance_records",
    "mfc_strings",
    "multiply",
    "parse_component_tree",
    "resolve_face_tessellation_layout",
    "resolve_layout",
    "resolve_tree_layout",
    "transform_from_tokens",
]
