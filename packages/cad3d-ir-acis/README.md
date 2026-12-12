# cad3d-ir-acis

`cad3d-ir-acis` imports ACIS and Autodesk ShapeManager models into `cad3d-ir`
through [cq-acis](https://github.com/monozukuri-ai/cq-acis): the text forms
(`.sat`, `.smt`) and the binary forms (`.sab`, `.smb`). cq-acis reads the
model and converts each body into an exact OCCT shape. The adapter writes one
glTF binary with the same conventions as the STEP adapter, and because the
shapes are exact B-Rep, the same model can be written as a STEP assembly
(`export_step`).

The form is read from the content, not from the suffix: a binary model starts
with a signature, a text model with a header of numbers (`sniff`). An `.smb`
file that is a Gerber layer, for example, is not taken for a model.

Lengths are converted to millimetres from the unit the header states. A
header without a unit is read as millimetres (`ACIS_UNIT_UNSET`).

A body that does not give a solid is not dropped when its faces can be built:

- a sheet, a body whose faces enclose no volume, is shown by its faces
  (`ACIS_BODY_SHEET`);
- a body that did not close into a solid is shown by the faces that could be
  built (`ACIS_BODY_FACES_ONLY`);
- the faces of such bodies that could not be built are left out and counted,
  with the reasons (`ACIS_FACES_MISSING`).

A body can hold parts that only touch along an edge, which more than two
faces then share (two blocks along a line). The faces at such an edge can be
sewn in more than one way, and a wrong pairing still closes. The solid is
kept when the conversion returns one solid per part and every solid has a
positive volume; otherwise the body is shown by its faces
(`geometry.non_manifold_split` among the reasons of `ACIS_BODY_FACES_ONLY`).

Colours follow the attributes of the model: the RGB attribute of ACIS and the
colour number and true colour of AutoCAD. A face takes its own colour, else
the one of its shell or lump, else the one of its body. A body is named from
the name a writer attached (`ATTRIB_XACIS_NAME`, `HKS_PART_NAME`,
`NameOfBody`, or a plain name attribute), and `Body_<n>` otherwise.

What the adapter does not do:

- A model stores no assembly: the file is one part and its bodies are listed
  side by side. The transform of a body is applied to its shape.
- Bodies without faces (wire bodies) are left out (`ACIS_BODY_WIRE`).
- A body with geometry the converter does not build and no face that can be
  built is left out (`ACIS_BODY_UNSUPPORTED`, `ACIS_BODY_FAILED`).
- By-layer and by-block colours, and colour number 7, name no colour of their
  own; such bodies use the default colour. Colours of edges and vertices are
  not read.
- The history a file stores after its bodies is not read
  (`ACIS_HISTORY_NOT_READ`).
- The save formats cq-acis reads are listed in its documentation. A format
  inside a supported band that was not verified with a file is read and
  marked (`ACIS_VERSION_UNVERIFIED`).

The distribution depends on `cad3d-ir`, `cad3d-ir-step` (tessellation and the
STEP writer) and `cq-acis[occt]`; the core distribution does not depend on
this adapter. cq-acis needs Python 3.11 or later: on Python 3.10 the package
installs without it and reading raises `AcisImportError`.

## Usage

```python
from pathlib import Path

from cad3d_ir import DirectoryResourceWriter
from cad3d_ir.importers import ImportOptions
from cad3d_ir_acis import AcisImporter, AcisLimits, export_step

result = AcisImporter(limits=AcisLimits(seconds=120)).import_file(
    Path("bracket.sat"),
    options=ImportOptions(
        strict=False, include_visualization_mesh=True, include_brep=False
    ),
    resources=DirectoryResourceWriter("converted"),
)
print(result.statistics["bodies_converted"], result.statistics["triangles"])
for item in result.diagnostics:
    print(item.code, item.message)

export_step(Path("bracket.sat"), Path("bracket.step"), schema="AP214")
```

```sh
cad3d-ir-acis bracket.sat converted --step bracket.step
```

`read_source` returns the model and its converted bodies once, so one read
can feed both `map_source` and `export_step`.

`AcisLimits(seconds=...)` bounds the conversion of the bodies. A body is not
started once that time has passed, nor when it is not expected to end within
it, judging by twice the time the faces converted so far have taken per face
(once a hundred faces have been converted); it is reported as skipped
(`ACIS_TIME_LIMIT`). One body is never interrupted, so a body that takes
longer than expected ends after the time allowed.
`max_bytes` refuses a larger file before it is parsed.

## Package layout

- One `part` `ProductDefinition` for the file with one `Configuration`
  (`Stored bodies`) that lists every body with a shape. A model has no
  occurrences.
- One `Body` per solid, sheet and body shown by its faces, named as above,
  with a `brep` representation when `include_brep` is set (one OCCT BREP
  resource per body, in the frame of the model; `approximate` when stored
  fits stand in). `properties.status` is `converted`, `sheet` or `faces`;
  `missing_faces` counts the faces that could not be built.
- One package `Visualization` (GLB, millimetres, Z up): one glTF node and one
  mesh per body, one material per colour (body colour, face colours by
  `TopExp::MapShapes` index).
- The source document's properties carry the form (`kind`: `sat`, `sab`,
  `smt` or `smb`), the save format, the product and the modeler of the
  header, and the millimetres per stored unit.

`export_step` writes a flat assembly: one component per body, named after the
body. A solid is written as a solid; a sheet and a body shown by its faces
are written as faces without a volume (`surfaces=False` leaves them out).
Colours are given to the solids and to single faces.

## Diagnostics

| Code | Meaning |
| --- | --- |
| `ACIS_EXACT_BREP` | Geometry is the B-Rep the model stores, converted to OCCT (info) |
| `ACIS_UNIT_SCALED` | Lengths are converted to millimetres from the unit of the header (info) |
| `ACIS_UNIT_UNSET` | The header states no length unit; lengths are read as millimetres |
| `ACIS_VERSION_UNVERIFIED` | The save format is read with the layouts of the formats next to it; no file of it was verified |
| `ACIS_COLOURS` | Bodies and faces carry the colour of their attributes, with counts (info) |
| `ACIS_APPROXIMATED_GEOMETRY` | Stored B-spline fits stand in for procedural curves and surfaces (info) |
| `ACIS_HISTORY_NOT_READ` | The history stored after the bodies is not read (info) |
| `ACIS_BODY_SHEET` | Bodies whose faces enclose no volume are shown by their faces (info) |
| `ACIS_BODY_FACES_ONLY` | Bodies that did not close into a solid are shown by the faces that could be built |
| `ACIS_FACES_MISSING` | Faces of the bodies shown by their faces that could not be built and are left out, with the reasons by converter code |
| `ACIS_BODY_WIRE` | Bodies without faces are left out (info) |
| `ACIS_BODY_UNSUPPORTED` | Bodies with geometry that is not converted, with reasons |
| `ACIS_BODY_FAILED` | Bodies that could not be built, with reasons |
| `ACIS_TIME_LIMIT` | Bodies not converted within the time allowed |
| `ACIS_MESH_FAILED` | Bodies that could not be tessellated, with their number |
| `ACIS_NO_BODY` | The model holds no body (error) |
| `ACIS_NO_GEOMETRY` | No body yielded a displayable shape (error) |
| `ACIS_KERNEL_MISSING` | cq-acis's occt extra is not installed (error) |
| `ACIS_LIMIT` | The file is above a resource limit (error) |
| `ACIS_READ_FAILED` | The model could not be read (error) |

`statistics` carries the form (`kind`), the save format, the product, the
millimetres per stored unit (`units_mm`, `unit_unset`), whether the save
format is unverified, body counts by outcome (`bodies_shown`,
`bodies_converted` for solids, `bodies_sheet`, `bodies_faces_only`,
`bodies_wire`, `bodies_unsupported`, `bodies_failed`, `bodies_skipped`), the
reasons by converter code, the missing faces, the named and coloured bodies
and the coloured faces, the counts of approximated curves and surfaces with
the largest fit tolerance, triangle counts and the read and conversion times,
so a caller can show what was and was not read.

## License

MIT, like `cad3d-ir` and cq-acis. ACIS is a registered trademark of Spatial
Corp. and Autodesk is a trademark of Autodesk, Inc.; this adapter reads the
saved files and ships no software of either.
