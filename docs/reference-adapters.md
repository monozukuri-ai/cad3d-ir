# Reference adapters and abstraction gates

## Dependency boundary

`cad3d-ir-step` is a separate distribution that depends on `cad3d-ir` and the
headless `cadquery-ocp-novtk` binding. The core distribution has no reverse
dependency on the adapter or Open CASCADE. Future native-format parsers should
likewise expose source-faithful typed models, with separate adapter packages
depending on both the parser and `cad3d-ir`.

## STEP AP242/XDE reference mapping

XDE is used because it distinguishes reusable shape definitions from located
assembly components and carries names and presentation data. The reference
mapping normalizes each XDE definition to a product with one resolved `Default`
configuration, each component path to an occurrence with a local transform,
and each leaf definition shape to a body backed by an external OCCT B-Rep
resource. STEP source units are normalized explicitly to package millimetres.

PMI/GD&T, presentation layers, and physical materials are detected but not yet
mapped. Their presence produces structured loss diagnostics instead of being
silently discarded. Configuration synthesis is also an explicit diagnostic.

## IGES through the same mapping

`IgesImporter` transfers IGES 5.x files with `IGESCAFControl_Reader` into the
same XDE document shape and reuses the STEP mapping. IGES files rarely carry
assembly structure, names or colours, so the resulting packages are usually a
flat list of parts; the units declared in the global section are reported in
`source_length_units` and normalized to package millimetres by OCCT.

## Display meshes

With `ImportOptions(include_visualization_mesh=True)` the adapter tessellates
every leaf definition once (`BRepMesh_IncrementalMesh`, linear deflection as a
ratio of the root bounding-box diagonal, parallel) and writes:

- one `mesh` representation per body (`role="visualization"`,
  `fidelity="derived"`, `derivation.relation="tessellated"`, with the B-Rep
  representation as `source_representation_id` when B-Rep is written); and
- one package `Visualization` whose GLB node tree mirrors the XDE occurrence
  tree. Occurrences of one definition reference the same glTF mesh, each node
  carries the IR occurrence id in `extras.id`, and every face and edge keeps a
  pick range so a viewer can resolve a picked triangle or segment back to the
  OCCT sub-shape index of that tessellation.

The GLB writer lives in the core (`cad3d_ir.mesh`) so that mesh-only importers
and future native-format adapters produce byte-compatible assets.

## SOLIDWORKS parts through sldkit display meshes

`cad3d-ir-sldprt` is the first native-format adapter. It depends on `sldkit`
and does not read the Parasolid B-Rep: the geometry is the tessellation that
SOLIDWORKS saved for its own display, returned by
`sldkit.decode_display_mesh_file` as packed `float32`/`uint32` buffers, which
the adapter hands to `GlbBuilder` unchanged. One shared vertex set carries the
positions and normals; one TRIANGLES primitive per saved colour lists
`[pick_id, first_index, index_count]` per face table in `extras.ranges`; one
LINES primitive holds the face outlines. Node `0` performs the same unit and
up-axis conversion as the STEP adapter, so a part and the STEP exported from
it coincide in a viewer.

The package is deliberately shallow: one source document with the internal
version, configuration names, custom properties and units from sldkit's
metadata parse; one part with one configuration; one body with a
`visualization` mesh representation and a body appearance when a colour was
saved; the saved preview image as a resource. Configurations are not
resolved (several mesh-bearing display streams are flagged), assemblies are
accepted only on request and flagged, drawings are rejected. Documents without
readable display data (older OLE2 `__Zip` streams) keep the metadata and the
preview image with a `SLDPRT_PREVIEW_ONLY` warning.

Its tests build SolidWorks documents in memory with the frame and table
grammar sldkit's tests use, so the repository ships no CAD file.

## eDrawings files through edrawings-kit display bundles

`packages/cad3d-ir-edrawings` maps eDrawings parts and assemblies (`.eprt`,
`.easm`: HOOPS Stream Files, alone or in a ZIP container) to the IR through
[edrawings-kit](https://github.com/monozukuri-ai/edrawings-kit). The kit's
`read_display` returns every body once as packed `float32`/`uint32` buffers in
the model's own units and every placement with a row-vector matrix, a component
name and path, a colour and its visibility, for one saved configuration and
display state. The adapter groups placements by name, path and matrix, groups
placements of the same bodies into one `part` product, and writes one GLB in
which each body is one vertex set, each distinct `(bodies, colours)` is one
mesh and each placement is one node with the converted column-vector matrix.
Positions and translations are scaled by the stream's `model_units`
(millimetres per unit; SOLIDWORKS writers omit it and store metres); axes are
kept. Placements are estimates, reported by `EDRAWINGS_PLACEMENT_ESTIMATED`.

Self-authored eDrawings 2026 fixtures (an OCCT box in millimetres, metres and
inches, and the `cad3d-ir-step` reference assembly) pin the unit rule and the
grouping; the rest of the suite builds HSF streams in memory. The package is
MIT, like the core.

## iCAD SX models through icadkit saved bodies

`packages/cad3d-ir-icad` maps one `.icd` file (iCAD SX keeps parts, the
assembly tree and the 2D drawing views in a single file) to the IR through
[icadkit](https://github.com/monozukuri-ai/icadkit):

- Every saved part record becomes a `ProductDefinition` with one
  `Configuration`; each child record is an `Occurrence` of its parent's
  configuration with the saved local transform, so the product tree is the
  iCAD part tree. External part references (other `.icd` files) are kept as
  products without bodies, listed as `SourceDependency` entries of the source
  document and reported by `ICD_EXTERNAL_PART_MISSING`.
- Geometry comes from `icadkit.read_part_shapes(frame="part")`: one OCCT
  compound per part from its saved final bodies (embedded Parasolid resources
  converted through parasolid-kit), else its V7L7 CSG result, else its native
  primitives. Parts whose solids are identical (same body payload hashes,
  source kinds, part-frame bounds and parity) share one glTF mesh; each part
  is one glTF node under its parent node. `include_brep` writes one OCCT BREP
  resource per distinct solid as an exact `brep` representation.
- `export_step` writes the same solids as a flat STEP assembly (one component
  per solid body, named after its part, shared referred products), using the
  STEP adapter's writer.
- Colours stay palette indices in iCAD and are not mapped
  (`ICD_APPEARANCE_NOT_MAPPED`); the 2D views are counted
  (`ICD_2D_VIEWS_PRESENT`) but belong to a 2D reader. Versions icadkit has
  not qualified fail closed (`ICD_VERSION_UNQUALIFIED`), as do legacy layouts
  without evaluable geometry (`ICD_LEGACY_VERSION_NO_GEOMETRY`).

The authored test models under `packages/cad3d-ir-icad/tests/data` were built
with icadkit's own fixture builders (a saved box, an external reference, a 2D
sheet); no iCAD-produced file is committed.

## Inventor parts through inventor-kit stored bodies

`packages/cad3d-ir-inventor` maps one Autodesk Inventor part (`.ipt`) to the
IR through [inventor-kit](https://github.com/monozukuri-ai/inventor-kit):

- The file becomes one `part` `ProductDefinition` with one `Configuration`
  named `Stored state`. A part has no occurrences. The source document's
  properties carry the segment major, the save version, the Inventor release
  derived from the major and the iProperties inventor-kit names.
- Geometry comes from `InventorDocument.convert_bodies(backend="occt")`: one
  OCCT solid per body of the stored B-Rep table, in millimetres, without
  CadQuery. Each converted body is one `Body` (`Body_<index>`), one glTF mesh
  and one node, built with `cad3d_ir_step.shapes.build_glb`. `include_brep`
  writes one OCCT BREP resource per body; it is `approximate` when stored
  B-spline fits stand in for procedural curves or surfaces
  (`INVENTOR_APPROXIMATED_GEOMETRY` gives their counts and the largest fit
  tolerance) and `exact` otherwise.
- Bodies that do not convert stay out of the package and are counted by
  outcome: geometry the converter does not build (`INVENTOR_BODY_UNSUPPORTED`,
  by geometry subtype), faces that do not close a volume
  (`INVENTOR_BODY_SHEET`) and failures (`INVENTOR_BODY_FAILED`).
- The stored table is mapped as it is. That it is the model state Inventor
  shows is not established (`INVENTOR_STATE_UNVERIFIED`,
  `properties.state_verified`); appearances are not read
  (`INVENTOR_APPEARANCE_NOT_READ`).
- A save generation outside those inventor-kit reads fails closed
  (`INVENTOR_SEGMENT_MAJOR_UNSUPPORTED`); one it frames like its verified
  neighbours is read with `INVENTOR_PROFILE_CANDIDATE`. Assemblies, drawings
  and presentations are reported (`INVENTOR_KIND_UNSUPPORTED`).
- The preview image the document stores is written as a `preview-image`
  resource whether or not a body converts, so a caller can fall back to it.
- `export_step` writes the converted solids as a flat STEP assembly, using the
  STEP adapter's writer.

The test parts under `packages/cad3d-ir-inventor/tests/data` were authored
with inventor-kit's part writer; no file produced by Inventor is committed.

## Fusion designs through buildf3d and cq-acis

`packages/cad3d-ir-fusion` maps one Autodesk Fusion design (`.f3d`) or design
package (`.f3z`) to the IR through
[buildf3d](https://github.com/monozukuri-ai/buildf3d) and cq-acis:

- buildf3d's assembly gives every placed component in the frame of the root
  design: the placement comes from a path pose record, then from the selected
  row of an operation table, then from the parent placement and the stored
  occurrence placement. The linked designs of an F3Z continue in place.
- Each placed component is one `ProductDefinition` (`part`, `assembly`, or
  `hybrid` when it holds bodies and occurrences). Occurrences carry the
  placement relative to their parent, in millimetres. Instances of one
  component share a `Configuration` when their children sit at the same
  places; where a path pose places the children of two instances differently,
  each gets its own configuration, so expanding the product graph gives the
  placements the design shows.
- A hidden occurrence stays in the package with `visible: false` and an empty
  configuration; it and hidden bodies are left out of the visualization
  (`FUSION_HIDDEN`).
- Geometry is the ASM body each current body names, converted by cq-acis to
  one OCCT solid in the frame of its component. The design stores
  centimetres; shapes and placements are in millimetres (`FUSION_UNIT_CM`).
  Each converted body is one `Body`, one shared glTF mesh and one node per
  placement, built with `cad3d_ir_step.shapes.build_glb`. `include_brep`
  writes one OCCT BREP resource per body.
- Colours follow the appearances of the design
  (`FUSION_APPEARANCE_COLOURS`). buildf3d gives each placed body the
  appearance applied to the body, else the one applied to the nearest
  occurrence above it, else the one of its physical material, and the colour
  of each appearance, stored beside its use or in the material library of the
  document. A face names an appearance of its own in an attribute of the ASM
  body; cq-acis maps the faces of the converted solid back to the stored
  faces. The design holds display (sRGB) values and the glTF materials hold
  linear ones. A placement that an occurrence appearance colours differently
  from the other placements of its body has a mesh of its own. Textures,
  transparency and other material properties are not read; when no colour is
  read the bodies use the default colour (`FUSION_APPEARANCE_NOT_READ`).
- Canvases, the images a design places on a plane of a component (the
  artwork on the two sides of a board, a reference picture), are not
  geometry. Each image is a `picture-image` resource and `metadata.pictures`
  lists the places: the occurrence IDs from the root design, the four corners
  in the frame of the component and the opacity (`FUSION_CANVASES_SHOWN`,
  `FUSION_CANVAS_SKIPPED`). The visualization GLB holds the bodies only, so a
  consumer of the meshes never meets a picture;
  `cad3d_ir_fusion.pictures.show_pictures` returns a copy with each picture
  as a rectangle that carries the image as an unlit texture, for display.
  Whether a canvas is hidden is not read.
- A body that does not close into a solid is shown by its faces, without a
  volume: a surface body of the design (`FUSION_BODY_SHEET`), and a body of
  which a face could not be built or of which the faces do not sew into a
  closed shell (`FUSION_BODY_FACES_ONLY`). The faces that could not be built
  are counted (`FUSION_FACES_MISSING`). The faces of such bodies are built
  after every body has been tried as a solid, and `faces_seconds` bounds that
  pass (`FUSION_BODY_SKIPPED`).
- A design that is modelled Y up is shown the way Fusion shows it. buildf3d
  reads the up direction and the front direction of the named views of the
  root design; when they are +Y and -Z, the root of the visualization GLB
  does not turn the model (`extras.cad3d_ir.source_up_axis` is `y`), where
  the root of every other design turns Z up to the Y up of glTF. The
  coordinates of the package, of the GLB below its root, of the BREP
  resources and of the STEP file are those of the design in both cases.
  `statistics` carries `up_axis`, `up_direction` and `front_direction`.
- Bodies without a shape stay out of the package and are counted by outcome:
  geometry the converter does not build (`FUSION_BODY_UNSUPPORTED`), failures
  (`FUSION_BODY_FAILED`) and bodies without a readable ASM body
  (`FUSION_BODY_MISSING`).
- Records in a layout buildf3d does not read are skipped and reported
  (`FUSION_DESIGN_PARTIAL`), as are components of linked designs the file
  does not hold (`FUSION_LINK_UNRESOLVED`).
- The preview image the design stores is written as a `preview-image`
  resource whether or not a body converts, so a caller can fall back to it.
- `export_step` writes the placed bodies as a flat STEP assembly, using the
  STEP adapter's writer, with the same body and face colours. A body shown
  by its faces is written as those faces, not as a solid.

The test designs under `packages/cad3d-ir-fusion/tests/data` were assembled
from the documented layouts with buildf3d's fixture builders and hold ASM
bodies authored with cq-acis; no file produced by Fusion is committed.

## ACIS models through cq-acis

`packages/cad3d-ir-acis` maps one ACIS or Autodesk ShapeManager model to the
IR through cq-acis: the text forms (`.sat`, `.smt`) and the binary forms
(`.sab`, `.smb`).

- The form is read from the content. A binary model starts with a signature;
  a text model starts with a line of four integers, the first being the save
  format, followed from format 200 on by a line of counted strings. The
  suffix does not decide: an `.smb` file that is a Gerber layer is not a
  model.
- A model stores no assembly. The file becomes one `part` `ProductDefinition`
  with one `Configuration` named `Stored bodies`, and has no occurrences. The
  transform of a body is applied to its shape. The source document's
  properties carry the form, the save format, the product and the modeler of
  the header and the millimetres per stored unit.
- Geometry comes from cq-acis, one body at a time, in millimetres: the unit
  of the header scales the lengths, and a header without a unit is read as
  millimetres (`ACIS_UNIT_UNSET`). A body that closes is one solid. A body
  whose faces enclose no volume is kept by its faces (`ACIS_BODY_SHEET`), and
  a body that did not close into a solid is kept by the faces that could be
  built (`ACIS_BODY_FACES_ONLY`); the faces that could not be built are left
  out and counted (`ACIS_FACES_MISSING`). Each kept
  body is one `Body` with `properties.status` (`converted`, `sheet` or
  `faces`), one glTF mesh and one node, built with
  `cad3d_ir_step.shapes.build_glb`. `include_brep` writes one OCCT BREP
  resource per body.
- An edge that more than two faces of a shell share joins closed parts that
  only touch there. The faces at such an edge can be sewn in more than one
  way, and a wrong pairing still closes. The solid of such a body is kept
  when the conversion returns one solid per part, each with a positive
  volume; otherwise the body is kept by its faces.
- Bodies without faces are left out (`ACIS_BODY_WIRE`), as are bodies with no
  face that can be built (`ACIS_BODY_UNSUPPORTED`, `ACIS_BODY_FAILED`).
  `AcisLimits(seconds=...)` bounds the conversion: a body that is not started
  within that time, or that is not expected to end within it at twice the
  time per face of the faces converted so far (once a hundred faces have
  been converted), is reported (`ACIS_TIME_LIMIT`).
- Colours follow the attributes (`ACIS_COLOURS`): the RGB attribute, whose
  values are laid out differently by save format, and the colour number and
  true colour AutoCAD attaches. A face takes its own colour, else the one of
  its shell or lump, else the one of its body. The attributes hold display
  (sRGB) values and the glTF materials hold linear ones. A body is named from
  the name a writer attached, and `Body_<n>` otherwise.
- A save format inside a band cq-acis reads that was not verified with a file
  is read and marked (`ACIS_VERSION_UNVERIFIED`). The history a file stores
  after its bodies is not read (`ACIS_HISTORY_NOT_READ`).
- `export_step` writes a flat STEP assembly, one component per body, using
  the STEP adapter's writer: a solid as a solid, a body kept by its faces as
  those faces, with the same body and face colours.

The test models under `packages/cad3d-ir-acis/tests/data` are written by a
script in that folder (polyhedra in the record layout of save format 700) and
one binary model by cq-acis's authoring; no file produced by a CAD system is
committed.

## First abstraction fixture

The repository-owned AP242 fixture contains a root assembly, a base plate, and
a located pin-pair subassembly containing two occurrences of one reusable pin
definition. An independent typed synthetic native-CAD fixture describes the
same source semantics and is mapped without calling STEP or XDE code.

The gate compares the package coordinate convention, product kinds, resolved
configuration graph, definition reuse, occurrence names and local transforms,
body bounds, representation role/fidelity, and linear-sRGB body appearance. It
does not compare source provenance, generated identifiers, conversion method,
resource encoding, topology namespace, or binary bytes because these are
expected to differ by adapter.

This gate demonstrates that the common model can represent the same small
assembly through two independent mappings. It does not validate SOLIDWORKS
parsing, native configurations, suppression, mates, feature history, or
project/PDM reference resolution. Those remain subsequent fixture gates.
