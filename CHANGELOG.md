# Changelog

## Unreleased

### cad3d-ir-sldprt 0.4.5

- `read_sketches(path)` returns the lines, arcs and circles of the sketches of
  a SOLIDWORKS part (SOLIDWORKS 2015 and later), in millimetres in the plane
  of each sketch, as `SketchScan` (`sketches`, each a `Sketch` of `SketchLine`
  and `SketchArc`). A part that holds no body can be shown from them.
  Construction geometry is marked. `scan_sketch_records(data)` does the same
  for a decompressed feature stream.
- A sketch is returned only when its tables are confirmed: every curve ends at
  points that exist, the points name the curve that ends there, an arc's ends
  are at one radius, and no record of another generation lies in between.
  Sketches that fail are counted in `rejected` with the reason, never
  returned in part. Curves in layouts that are not read (ellipses, splines,
  text, curves tied to other geometry) are counted in `Sketch.unread_curves`;
  sketches that hold only such curves, in `SketchScan.unread`.
- Not read: the plane a sketch lies on, 3D sketches, pictures pasted into
  sketches (their number is `SketchScan.pictures`), and sketches written
  before SOLIDWORKS 2015. The importer is unchanged.

### cad3d-ir-sldprt 0.4.4

- `read_stored_body_streams(path)` returns the Parasolid transmit streams a
  SOLIDWORKS part stores: the partition of each configuration
  (`Contents/Config-<n>-Partition`) and the bodies owned by single features
  (`Config-<n>-FeatureBodies/LocalBodies`), from modern and OLE2 containers.
  A part saved without display data can be shown from them by a Parasolid
  reader. The streams are returned as stored, as `StoredBodyStream` (origin,
  configuration, block, kind `partition` / `deltas` / `bodies`, schema token,
  bytes); `stored_body_candidates` keeps the ones that hold bodies,
  partitions first. Nothing of the B-Rep is decoded and the importer is
  unchanged. OLE2 parts of the older `__Zip` generation keep their bodies in
  `Contents/Config-<n>-Body`, which is not read.

### cad3d-ir-fusion 0.1.4

- A design that is modelled Y up is shown the way Fusion shows it. The root of
  the GLB no longer turns such a design as if it were Z up
  (`extras.cad3d_ir.source_up_axis` is `y`). The coordinates of the package,
  of the GLB below its root, of the BREP resources and of the STEP file are
  those of the design, as before.
- `FusionSource.up_direction` and `front_direction` give the directions of the
  named views of the root design, `FusionSource.up_axis` is `y` for a design
  modelled Y up (up +Y, front view along -Z) and `z` otherwise, and
  `statistics` carries the three (`up_axis`, `up_direction`,
  `front_direction`). A design with other directions, or one whose directions
  are not read, counts as Z up.
- Requires buildf3d 0.5, which reads these directions, and cad3d-ir-step
  0.4.7.

### cad3d-ir-step 0.4.7

- `cad3d_ir_step.shapes.build_glb(..., up_axis="y")` writes a model that is
  Y up: the root of the GLB scales it and does not turn it. The default,
  `"z"`, is the behaviour so far.

### cad3d-ir-inventor 0.1.2

- `cad3d_ir_inventor.__version__` and the `adapter_version` of the package
  give the version of the distribution. 0.1.1, which moved the adapter to
  `inventor-kit>=0.11`, still gave 0.1.0. Nothing else changes.

### cad3d-ir-fusion 0.1.3

- A body that does not close into a solid is shown by its faces instead of
  being left out: a surface body of the design (status `sheet`,
  `FUSION_BODY_SHEET`), and a body of which a face could not be built or of
  which the faces do not sew into a closed shell (status `faces`,
  `FUSION_BODY_FACES_ONLY`). Such a body has a shape and no volume;
  `BodyRecord.solid` tells the two kinds apart. The faces that could not be
  built are counted (`BodyRecord.missing_faces`, `missing_reasons`,
  `FUSION_FACES_MISSING`). A body of which no face can be built is left out
  as before.
- Every body is first converted as a solid; the faces of the bodies that did
  not close are built after that, the bodies with the fewest faces first.
  `read_source(..., faces_seconds=...)` and `FusionImporter(faces_seconds=...)`
  bound that second pass by the time since the start of the conversion; a
  body it does not reach is left out with status `skipped`
  (`FUSION_BODY_SKIPPED`). The default builds the faces of every such body.
- `export_step` writes these bodies as faces and counts them in
  `FusionStepResult.surface_bodies`; `bodies` counts the solids.
  `surfaces=False` leaves them out. A colour of such a body is given to its
  faces.
- `statistics` gains `bodies_shown`, `bodies_sheet`, `bodies_faces_only`,
  `bodies_skipped`, `missing_faces` and `faces_only_reasons`.
  `bodies_converted` counts the solids, as before. `bodies_open_shell` keeps
  the count of the surface bodies, which are now shown.
- `FUSION_BODY_SHEET` now says that the bodies are shown (`preserved`, with
  `faces` in its details); up to 0.1.2 it said that they were left out.
- The `cad3d-ir-fusion` command names the bodies shown as faces after the
  count of the converted ones, and the bodies written as faces to the STEP
  file, when there are any.
- Needs `cq-acis>=0.4.8`.

### cad3d-ir-acis 0.1.0

- New workspace member `packages/cad3d-ir-acis`: ACIS and Autodesk
  ShapeManager models (`.sat`, `.sab`, `.smt`, `.smb`) through cq-acis 0.4.8
  or later. MIT licensed; needs Python 3.11 or later (on Python 3.10 the
  package installs without cq-acis and reading raises `AcisImportError`).
- `AcisImporter`, `read_source`, `map_source`, `classify`, `export_step` and
  the `cad3d-ir-acis` command, shaped like the other exact-geometry adapters.
  `sniff` tells the form of a model from its first bytes (`sat`, `smt`, `sab`
  or `smb`), independently of the suffix.
- The file is one `part` whose bodies are listed in one configuration; a
  model stores no assembly. Lengths are in millimetres, from the unit of the
  header; a header without a unit is read as millimetres and reported.
- A body that does not give a solid is kept when its faces can be built: a
  sheet by its faces, and a body that did not close by the faces that could
  be built. The faces that could not be built are reported as left out, with
  their number and the reasons. Wire bodies are left out.
- A body whose parts only touch along an edge is kept as solids when the
  conversion returns one solid per part, each with a positive volume, and by
  its faces otherwise: the faces at an edge that more than two faces share
  can be sewn in more than one way, and a wrong pairing still closes.
- Colours come from the RGB attribute and from the colour number and true
  colour AutoCAD attaches; names from the name attributes writers attach.
- `AcisLimits(seconds=...)` bounds the conversion of the bodies; a body that
  is not started within that time, or that is not expected to end within it
  at twice the time per face of the faces converted so far (once a hundred
  faces have been converted), is reported as skipped. `max_bytes` refuses a
  larger file before it is parsed.
- `export_step` writes one component per body: solids as solids, bodies kept
  by their faces as faces (`surfaces=False` leaves those out), with the body
  and face colours.
- A save format that was not verified with a file is read and marked.

### cad3d-ir-edrawings 0.3.4

- `EdrawingsImporter(scale_mm_per_unit=...)` and the same argument of
  `read_source` state how many millimetres one unit of the stream is. It is
  for an HSF stream taken out of another container that gives the scale, such
  as the W3D graphics of a DWF 3D section (the units of the section times the
  scale of the resource's transform): such a stream carries no `model_units`
  and is not in metres. The argument replaces both the stream's `model_units`
  and the metre default, and must be a positive finite number. Reading a W3D
  stream itself needs edrawings-kit 0.2.10 or later; the requirement of the
  package is unchanged.
- `statistics["scale_source"]` and `metadata["edrawings"]["scale_source"]`
  say where the scale comes from: `option`, `model_units` or `default`.
- The command line takes `--scale-mm-per-unit`.
- eDrawings files import as before; apart from `scale_source` and the adapter
  version the package and the GLB are unchanged.

### cad3d-ir-fusion 0.1.2

- Canvases of a design, the images it places on a plane of a component (the
  artwork on the two sides of a board, a reference picture), are kept as
  pictures. The image files are resources of the package
  (`properties.role == "picture-image"`) and `metadata.pictures` lists each
  place a shown component puts one: its name, its resource, the occurrence
  IDs from the root design, the four corners in millimetres and the opacity.
  `FUSION_CANVASES_SHOWN` counts them; `FUSION_CANVAS_SKIPPED` names the
  images that the file does not hold, that are neither PNG nor JPEG, or that
  are too large.
- New module `cad3d_ir_fusion.pictures`. `show_pictures` returns the
  visualization GLB with each picture as a rectangle that carries the image
  as an unlit texture, 0.01 mm in front of its plane, for display. The GLB of
  the package, the BREP resources and `export_step` hold the bodies only, as
  before.
- Whether a canvas is hidden is not read: a canvas of a shown component is
  listed.
- `FusionSource.canvases`, `Instance.canvases` and `CanvasRecord`;
  `statistics` gains `canvases`, `canvases_skipped` and `pictures`.
- Needs `buildf3d>=0.4` (canvases). New test designs `board.f3d` and
  `rack.f3z`.

### cad3d-ir-fusion 0.1.1

- Colours follow the appearances of the design. A placed body takes the
  appearance applied to the body, else the one applied to the nearest
  occurrence above it, else the one of its physical material; a face with an
  appearance of its own keeps it. The GLB and `export_step` carry the colours,
  and `FUSION_APPEARANCE_COLOURS` reports how many placed bodies and faces
  have one. A placement that an occurrence appearance colours differently
  from the other placements of its body gets a mesh of its own. Textures and
  transparency are not read.
- `FUSION_APPEARANCE_NOT_READ` is now reported only when no colour was read.
- `Placement.colour`, `Instance.colours`, `BodyRecord.face_colours` and
  `BodyRecord.material_name`; `statistics` gains `coloured_placements`,
  `coloured_faces` and `bodies_with_face_colours`, and
  `FusionStepResult` gains `coloured_placements` and `coloured_faces`.
- Needs `buildf3d>=0.3` (appearances) and `cq-acis[occt]>=0.4.5`
  (`CadQueryConverter.source_faces`). The test designs now carry appearances.
- `export_step` writes one shape per body and colour and gives every colour to
  a solid or a face, so a body of several solids and a placement coloured by
  an occurrence appearance keep their colour in other readers.
- `FUSION_MESH_FAILED` counts a body once when it has several meshes.

### cad3d-ir-fusion 0.1.0 (new)

- New workspace member `packages/cad3d-ir-fusion`: an importer for Autodesk
  Fusion designs and design packages (`.f3d`, `.f3z`) through
  `buildf3d>=0.2` and `cq-acis[occt]>=0.4.4`. buildf3d reads the component
  tree and places every occurrence (path pose records, operation tables,
  stored placements), with the linked designs of an F3Z expanded in place;
  cq-acis converts the current bodies of the shown components to exact OCCT
  solids. Lengths go from centimetres to millimetres.
- One product per placed component, occurrences with placements relative to
  their parent, and a configuration per distinct arrangement of a component's
  children, so the product graph expands to the placements the design shows.
  Hidden occurrences stay in the package with `visible: false`; they and
  hidden bodies are left out of the GLB.
- The same GLB layout as the other B-Rep adapters (one node per shown
  occurrence, one shared mesh per body), optional OCCT BREP resources, the
  stored preview image as a resource, and `export_step` for a flat STEP
  assembly of the placed solids.
- Bodies that do not convert are left out and counted by outcome
  (`FUSION_BODY_UNSUPPORTED`, `FUSION_BODY_SHEET`, `FUSION_BODY_FAILED`,
  `FUSION_BODY_MISSING`); records buildf3d does not read and linked designs
  the file does not hold are reported (`FUSION_DESIGN_PARTIAL`,
  `FUSION_LINK_UNRESOLVED`). Appearances are not read.
- MIT, like buildf3d and cq-acis. Both need Python 3.11 or later; on Python
  3.10 the package installs without them and reading raises
  `FusionImportError`.

### cad3d-ir-edrawings 0.3.3

- Large assemblies import faster. The bounds of a placement no longer visit
  the eight corners of the box of every body: a rounded sum never decreases
  when one of its terms grows, so the smallest and the largest value of each
  coordinate follow from the smaller and the larger product of each pair. A
  placement whose result could depend on which corner supplies it (a
  coordinate of exactly zero, values that are not finite) is still scanned
  corner by corner, so the bounds are the same to the last bit.
- The bounds of a body come from the GLB builder, which has scanned the
  positions for its accessor, instead of being read from the buffer again.
- The package and the GLB are the same as before, apart from the adapter
  version they record. Requires cad3d-ir 0.3.1.

### cad3d-ir 0.3.1

- `GlbBuilder.vertex_bounds(vertices)` returns the bounds of a vertex set
  registered with `add_vertices`: the `min` and `max` of its position
  accessor. The positions of a vertex set are scanned once, where they were
  scanned twice.
- `GlbBuilder.build()` copies the binary buffer once, into the result. It
  used to be copied three times, and the buffer of a large assembly holds
  hundreds of megabytes.
- Validation walks the models of a package without recursive generators;
  numbers and strings are told apart by exact type and never queued. The
  models are visited in the same order.
- GLB output and validation results are unchanged.

### cad3d-ir-parasolid 0.3.4

- Large files import faster. The adapter asks parasolid-kit for a conversion
  that does not measure the shape it built (`to_occt(measure=False)`): the
  optimal bounding box, the surface area and the volume of the kernel shape
  were computed for every file and read by nothing here. BRepCheck still
  decides whether the shape is shown with the `PARASOLID_SHAPE_INVALID`
  warning.
- The package and the GLB are the same as before, apart from the versions
  they record. Requires parasolid-kit 0.4.1.

### cad3d-ir-parasolid 0.3.3

- Assemblies and instances are named from the file. The name attribute
  (`SDL/TYSA_NAME`, else `SDL/TYSA_UNAME`) was read on bodies only: every
  assembly product was `assembly <n>` and an occurrence was called after the
  body or assembly it places. An assembly that carries the attribute now
  gives its product that name, and an instance that carries it names its
  occurrence and its GLB node. Files without these attributes are read as
  before.
- Statistics: new `named_assemblies` and `named_instances`.
  `Classification` gains `assembly_names` and `instance_names`.

### cad3d-ir-step 0.4.6

- Names written in a code page are read. Part 21 allows ASCII with `\X2\`
  escapes in a string, but many writers put the bytes of the machine's code
  page between the quotes, and OCCT reads them as UTF-8: product names from
  such files came out as mojibake. The importer now looks at the strings that
  hold bytes outside ASCII and, when they are not valid UTF-8, takes them for
  the code page they point to: Shift_JIS (CP932), EUC-JP, GBK or
  Windows-1252 (`cad3d_ir_step.encoding`). Files in ASCII or UTF-8 are read
  as before.
- The strings are decoded by Python's codecs, not by OCCT: its Shift_JIS
  conversion drops a name that holds a vendor extension (circled digits, IBM
  kanji) and passes half-width katakana through, and its GB conversion
  misreads the characters GBK adds to GB 2312. The file is read with a code
  page that keeps the bytes (`iso8859-1`; the OCCT setting is process-wide
  and is put back after the transfer) and every name in the XCAF document is
  rewritten from them, so `cad3d_ir_step.export` writes the names in the
  Part 21 form too.
- The file names of AP214 external references are decoded the same way
  (`SourceDocument.dependencies`, `STEP_EXTERNAL_REFERENCES_NOT_READ`).
- New info diagnostic `STEP_TEXT_CODEPAGE_ASSUMED` (`details.codepage`:
  `SJIS`, `EUC`, `GB`, `CP1252` or `iso8859-1`) and
  `statistics["text_codepage"]`. `XdeTransfer` and `XdeReadResult` gain
  `text_codepage`.
- A label without a name is no longer asked for its name attribute: doing so
  crashes in OCP.

### cad3d-ir-edrawings 0.3.2

- Assemblies are nested. The display bundle names the components above every
  placement (`Frame-1/Bracket-2/Bolt-3`), and the importer used to keep that
  only as a string: every placement was an occurrence directly under the
  root, thousands in one flat list for a large assembly. Each prefix of a
  component path is now a sub-assembly: an `assembly` product with a
  configuration that lists what is directly under it, and an `Occurrence`
  placed with the identity (the placements keep their matrices in the root's
  coordinates, so the geometry does not move). A component with bodies of its
  own next to sub-components holds them as a part of the same name.
- The GLB nests the same way: a sub-assembly is a node without a mesh or a
  matrix, with its occurrence id in `extras.id`, holding the nodes under it.
  Nodes follow the order of the product structure. A sub-assembly with
  nothing shown has no node. Meshes, matrices and the placed geometry are
  unchanged.
- Instance names written the SOLIDWORKS way (`Bolt-3@Bracket-2`) drop the
  owner: the occurrence is `Bolt-3`, under the sub-assembly that owns it.
- Statistics gain `assemblies`, `component_depth` and `placements`;
  `occurrences` and the visualization's `nodes` now count the sub-assemblies
  too. `cad3d_ir_edrawings.display`: new `GlbGroup`; `GlbPlacement` gains
  `parent`; `build_display_glb` takes `groups`.

### cad3d-ir-sldprt 0.4.3

- Assemblies are nested. Every component instance used to be an occurrence
  directly under the root, a nested one named by its whole path
  (`Sub-1/Bolt-2`). A sub-assembly is now an `assembly` product with a
  configuration that lists what is directly under it and an `Occurrence`
  placed with the identity; the instances inside keep their placement in the
  root assembly's coordinates and are named by their own name (`Bolt-2`).
  The same holds for the three layouts (`DisplayLists` records,
  `FaceTessellations` directory, component tree alone).
- Instances of the same component share one product, configuration and body:
  the same document and configuration in a `DisplayLists` assembly, the same
  owner of the tables in a `FaceTessellations` assembly, the same model of
  the component tree otherwise, as long as they show the same tables. Before,
  every instance had a product of its own.
- The GLB nests the same way: a sub-assembly is a node without a mesh or a
  matrix, with its occurrence id in `extras.id`, written just before the
  first node under it. A sub-assembly with nothing drawn has no node. Meshes,
  matrices and the placed geometry are unchanged.
- Statistics: `parts` counts the part products, `assemblies` the root and the
  sub-assemblies, new `subassemblies`; `occurrences` and the visualization's
  `nodes` count the sub-assemblies too.
- `cad3d_ir_sldprt.assembly`: `TreeLeaf` gains `model`; every instance now
  carries a `definition`. `cad3d_ir_sldprt.display`: new `AssemblyNode` and
  `AssemblyGroup`; `build_assembly_glb` takes them and `groups` (the plain
  item tuples still work).

### cad3d-ir-sldprt 0.4.2

- Components without display data stay in the product structure. A
  component the assembly holds no face table for (a part without bodies, a
  hidden component saved without tables, a component whose display data is
  not in the file) used to be left out of the package; only a hidden one of
  a `DisplayLists` assembly was kept, without its placement. It is now an
  `Occurrence` with its product and a configuration without a body, at the
  placement the assembly gives it, in the order of the assembly. The GLB is
  unchanged: such a component has no node.
- An assembly whose file holds no display data at all maps to its product
  structure instead of an empty package. Assemblies saved by SOLIDWORKS 2023
  and later keep the tessellation in `FaceTessellations` streams; a file
  without them has only the environment stream, without a single face table
  in it, which was reported as an unreadable display stream. The components of
  `swXmlContents/COMPINSTANCETREE` now become occurrences without bodies
  (`metadata.placement_source` `component_tree`), there is still no
  visualization, and `SLDPRT_PREVIEW_ONLY` / `SLDPRT_NO_DISPLAY_DATA` carry
  `details.reason` `display_not_saved`. The same applies to an assembly of
  any release without a display stream. `strict` still raises for a document
  that has nothing to show.
- New diagnostic `SLDASM_COMPONENTS_WITHOUT_BODIES` (info): active components
  that have nothing to display. The component tree keeps a modification stamp
  for a model SOLIDWORKS has had loaded and, in the releases that record one,
  its bounding box; such a model without a box, or with one without volume,
  is a part of sketches or reference geometry. These components are not
  counted as missing. Where the tree records no boxes for components the
  question is left open and the component is reported by
  `SLDASM_COMPONENTS_WITHOUT_DISPLAY`.
- `SLDASM_COMPONENTS_WITHOUT_DISPLAY` is reported for `FaceTessellations`
  assemblies too and gains `details.source` and `details.all` (the file holds
  no display data at all). Its message no longer guesses at a reason.
  Statistics gain `components_without_bodies`.
- `cad3d_ir_sldprt.assembly`: new `resolve_tree_layout`; `TreeLeaf` gains
  `kind`, `loaded`, `bounds` and `has_volume`; `ComponentTree` gains
  `component_bounds` and `nothing_to_display`; `InstanceRecord` gains
  `source_path`; `AssemblyLayout` gains `components_without_bodies` and the
  source `component_tree`. `AssemblyLayout.placed_instances` lists the
  instances that are drawn, so it leaves out the ones without tables.

### cad3d-ir-sldprt 0.4.1

- `DisplayLists` assemblies (saved before SOLIDWORKS 2023) are placed
  completely. The instance records of the display stream are read as the
  files write them: one record per component instance at every nesting
  level, with a root-first path (`<sub>-<n>@<assembly>/<name>-<n>@<sub>`),
  the instance's placement in the root assembly and the document and
  configuration it refers to. Before, only top-level records were matched,
  nested components stayed at their stored coordinates, and a component used
  more than once was drawn once: the tables follow the first instance of a
  document and configuration only, and the later instances were dropped.
  They now display the tables of the first instance (one shared glTF mesh),
  each at its own placement.
- The placement comes from the record itself, so it no longer depends on
  matching instance names against the component list, and assemblies in the
  older OLE2 container, for which sldkit lists no components, are placed too.
  A record whose placement cannot be read falls back to the `swTransform`
  chain of the component tree. Hidden and suppressed states are taken from
  the component tree at every level; the tree is also read from the deflated
  `COMPINSTANCETREE__ZLB` stream of older files.
- The assembly's name is taken from the instance records. Versions that write
  no name after the display header used to yield the first record as the
  name, after which no record matched and the whole assembly was shown
  unplaced (`SLDASM_PLACEMENT_UNRESOLVED`).
- `Visualization.bounds` of an assembly are the bounds of the placed
  instances (the box around each instance's placed bounding box). They used
  to be the bounds of the tables as stored, before any placement.
- New diagnostic `SLDASM_COMPONENTS_WITHOUT_DISPLAY` (warning): components
  that are neither hidden nor suppressed but have no display data in the
  assembly. `SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS` gains
  `details.repeated`; statistics gain `repeated_instances` and
  `components_without_display`, metadata `repeated_instances`.
- `cad3d_ir_sldprt.assembly`: new `display_records`; `InstanceRecord` gains
  `chain`, `matrix`, `definition` and `kind`; `PlacedInstance` gains `shared`;
  `AssemblyLayout` gains `repeated_placed` and `records_without_tables`.
  `assembly_name` and `instance_records` keep their signatures.

### cad3d-ir-step 0.4.5

- External file references are not followed. A STEP file can keep the
  geometry of its products in other files and name them (AP214 external
  references); OCCT opens every such file while it transfers the model,
  relative to the directory of the file being read or wherever an absolute or
  `..` path points. The importer now removes those names from the in-memory
  model between the read and the transfer, so it reads the one file it was
  given. The declared files are listed in `SourceDocument.dependencies`
  (`kind="component"`, the declared string in `uri`, the file name in `name`)
  and reported by the new warning `STEP_EXTERNAL_REFERENCES_NOT_READ`
  (`details.count`, `details.references` with file names only);
  `statistics["external_references"]` counts them. The products they define
  are present and empty. The same applies to `cad3d_ir_step.export`, which
  reads its source through the same transfer. IGES is not affected: its
  reader does not open external reference files.
- A sub-assembly placed more than once no longer repeats its components in
  the package. The explorer visits a sub-assembly once per placement and the
  importer added one `Occurrence` per visit to the sub-assembly's
  configuration, so walking the product graph from the root yielded more
  placements than the assembly has. There is now one `Occurrence` per
  component of each definition; `statistics["occurrences"]` counts those.
  The visualization is unchanged: it has one node per expanded placement,
  and the nodes of a component reached through several placements of its
  parent carry the same occurrence id in `extras.id`.
- `read_xde` accepts a transfer that returns the new `XdeTransfer`
  (`source_length_units`, `external_references`) as well as the tuple of
  length units; `XdeReadResult.external_references` carries the names.

### cad3d-ir-edrawings 0.3.1

- Mapping a part with many bodies is no longer quadratic. The colour of a
  body in a placement was found by searching the placement's members from
  the start, once per body and per placement of the part, so the time grew
  with the square of the number of bodies and a part with tens of thousands
  of them spent most of the import there. Each placement now keeps a table
  from body to colour. The package and the GLB are the same as before,
  apart from the adapter version they record.

### cad3d-ir-step 0.4.4

- `mesh_shape` meshes a face with more than 256 wires (`HEAVY_FACE_WIRES`)
  with OCCT's Delabella base algorithm before the regular pass, which keeps
  that triangulation and reuses the polygons of its edges for the faces next
  to it. The default Delaunay base indexes the circumcircles of its triangles
  in a grid sized by the smallest boundary segments, so a large face with
  thousands of small holes took minutes and several gigabytes to mesh;
  Delabella makes the same number of triangles in seconds. Other faces mesh
  as before. Every adapter that builds its GLB with `mesh_shape` (STEP, IGES,
  iCAD SX, Parasolid, Inventor) gains it.

### cad3d-ir-inventor 0.1.0 (new)

- New workspace member `packages/cad3d-ir-inventor`: an importer for Autodesk
  Inventor parts (`.ipt`) through `inventor-kit[occt]>=0.10`. The B-Rep table
  the part stores is converted to exact OCCT bodies in millimetres
  (`convert_bodies(backend="occt")`, without CadQuery), each body becomes one
  `Body` and one glTF node of the usual GLB layout, and `export_step` writes
  the same solids as a flat STEP assembly named `Body_<index>`.
- The package says what was read: the segment major, save version and the
  Inventor release derived from the major, the iProperties inventor-kit names,
  and the stored preview image as a `preview-image` resource (written also
  when no body converts).
- Diagnostics separate the outcomes: bodies on geometry that is not converted
  (`INVENTOR_BODY_UNSUPPORTED`, by geometry subtype), bodies whose faces do
  not close a volume (`INVENTOR_BODY_SHEET`), failed bodies
  (`INVENTOR_BODY_FAILED`), stored B-spline fits standing in for procedural
  curves and surfaces (`INVENTOR_APPROXIMATED_GEOMETRY`, with the largest fit
  tolerance; the `brep` representation of such a body is `approximate`), a
  save generation read as a candidate (`INVENTOR_PROFILE_CANDIDATE`) and one
  outside those inventor-kit reads (`INVENTOR_SEGMENT_MAJOR_UNSUPPORTED`).
  The stored table is shown as it is (`INVENTOR_STATE_UNVERIFIED`), and
  appearances are not read (`INVENTOR_APPEARANCE_NOT_READ`).
- Assemblies, drawings and presentations are reported
  (`INVENTOR_KIND_UNSUPPORTED`), not converted.
- PolyForm Noncommercial 1.0.0, following inventor-kit. inventor-kit needs
  Python 3.11 or later; on Python 3.10 the package installs without it and
  reading raises `InventorImportError`.

### cad3d-ir-step 0.4.3

- New module `cad3d_ir_step.shapes`: the helpers that turn exact body shapes
  into the adapters' glTF binary (`GlbNode`, `GlbResult`, `build_glb`), bounds
  and matrix helpers, `location_from_matrix`, `face_pick_ids` and
  `brep_bytes`. They moved here from `cad3d_ir_parasolid.shapes` unchanged so
  that adapters of other exact B-Rep formats share them.

### cad3d-ir-parasolid 0.3.2

- `cad3d_ir_parasolid.shapes` re-exports the helpers from
  `cad3d_ir_step.shapes`; the names and behaviour are unchanged. Requires
  `cad3d-ir-step>=0.4.3`.

### cad3d-ir-sldprt 0.4.0

- Places the assemblies that SOLIDWORKS 2023 and later save with
  `FaceTessellations` sections (sldkit 0.3.3 returns their directory as
  `mesh.instances` and tags each table with its owner). Every occurrence with
  tables becomes an occurrence of the package: a top-level one takes its
  component's `swTransform`, a repeated one shares the owner's tables, and a
  nested one composes the sub-assembly transform with the child `swReference`
  transforms read from `swXmlContents/COMPINSTANCETREE`, root first. Before
  this the adapter saw no tables in these files and fell back to the preview
  image.
- Instances that display the same face tables share one glTF mesh under
  separate nodes, so a pattern of twenty bolts carries one copy of the bolt.
  The mesh `extras.id` names the first instance's body.
- `SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS` and
  `SLDASM_PLACEMENT_UNRESOLVED` report `source` (`display_lists` or
  `face_tessellations`); the former also counts the `nested` occurrences it
  placed. The package metadata and statistics add `placement_source` and
  `nested_placed_instances`. Nested occurrences are named
  `<sub>-<m>/<name>-<n>`.
- The directory keeps the occurrence names from the time the tessellation
  was saved, so after the components were renamed no name matches the
  component list. When the directory lists exactly the component tree's part
  occurrences in order (same count, instance numbers and nesting depth), the
  unmatched occurrences are placed by that position and
  `SLDASM_PLACEMENT_BY_TREE_ORDER` (warning, `approximated`) says so;
  otherwise they stay unplaced as before.
- An instance without a placement no longer becomes an occurrence with an
  identity transform drawn beside the root body's copy of the same tables;
  its tables stay in the root body only (`SLDASM_PLACEMENT_UNRESOLVED`).
- Requires `sldkit>=0.3.3`.

### cad3d-ir-icad 0.3.1

- Accepts `cad3d-ir-step` 0.4, which adds the direct mesh writer and leaves
  the `export` and `tessellate` modules this adapter uses unchanged. The
  0.3.0 pin (`<0.4`) made the adapter uninstallable next to cad3d-ir-step
  0.4.0.
- The README and the tests follow icadkit 0.3.14, which qualified V8L4: the
  example of a version that fails closed with `ICD_VERSION_UNQUALIFIED` is now
  V8L5. Which versions are qualified is icadkit's
  (`icadkit.qualified_versions()`), not the adapter's.

### cad3d-ir-parasolid 0.3.1

- Accepts `cad3d-ir-step` 0.4 for the same reason as cad3d-ir-icad 0.3.1.

### cad3d-ir-parasolid 0.3.0 (new)

- New workspace member `packages/cad3d-ir-parasolid`: an importer for
  Parasolid transmit files (`.x_t`, `.x_b`, `.xmt_txt`, `.xmt_bin`) through
  `parasolid-kit[occt]>=0.3.12`. The file's own B-Rep is converted to exact
  OCCT bodies (metres to millimetres; the faces whose construction fails are
  dropped and reported, the body is kept as an open shell, and a shape that
  OCCT's BRepCheck rejects is shown as built with a warning), the assembly
  instances the file stores become occurrences with their transforms, the
  `SDL/TYSA_COLOUR` and `SDL/TYSA_NAME` attributes become body and face
  colours and body names, and one GLB in millimetres shares a mesh between
  the placements of a body. `export_step` writes the converted bodies as a
  named, coloured STEP assembly. Files whose schema key no built-in profile
  covers fail closed with `PARASOLID_SCHEMA_UNSUPPORTED`, naming the stream's
  own key (read with parasolid-kit's header inspection, since the common
  header's `SCH=` line names the writer's native schema instead); the
  writer's application and Parasolid version are reported from the common
  header. Reported through `PARASOLID_*` diagnostics and statistics; MIT,
  like the core.

### cad3d-ir-step 0.4.2

- `StepImporter` sets `read.step.tessellated` explicitly, so AP242 tessellated
  geometry (`TRIANGULATED_FACE`) is read whatever the OCCT default is. Faces
  that carry only tessellation (no surface) are counted in the package
  visualization's statistics (`faces`, `tessellated_faces`) and reported with
  `STEP_TESSELLATED_FACES`.
- `export_step` writes tessellated-only faces only when the schema is AP242
  (`STEP_TESSELLATED_WRITTEN`). AP203 and AP214 have no tessellated entities;
  such faces are now left out with `STEP_TESSELLATED_NOT_WRITTEN` instead of
  being written as AP242 entities inside an AP203 / AP214 file. The result
  reports `faces` and `tessellated_faces`.

### cad3d-ir-step 0.4.1

- `write_mesh_step(..., schema="AP242", representation="tessellated")` writes
  the parts and placements of the direct writer as AP242 tessellated geometry:
  one `COORDINATES_LIST` of welded points per part, a `TRIANGULATED_FACE` per
  vertex set of the source mesh carrying its vertex normals (`normals=False`
  leaves them out), grouped into a `TESSELLATED_SOLID` where the triangles
  close and a `TESSELLATED_SHELL` elsewhere, inside a
  `TESSELLATED_SHAPE_REPRESENTATION`. The result reports
  `representation` and `tessellated_faces`, and its first diagnostic is
  `STEP_MESH_TESSELLATED` instead of `STEP_MESH_SOLID_FACETED`. About a tenth
  of the size of the B-rep form; Open CASCADE reads it with
  `read.step.tessellated` on, HOOPS Exchange readers (eDrawings) directly.
- `estimate_mesh_step(scene, representation=..., normals=...)` sizes that
  form from `TESSELLATED_BYTES_PER_TRIANGLE`, `TESSELLATED_BYTES_PER_VERTEX`
  and `TESSELLATED_BYTES_PER_NORMAL`, and now reports the vertex count.
- `cad3d-ir-step-export --mode direct` takes `--representation tessellated`
  and `--no-normals`.

### cad3d-ir-step 0.4.0

- `write_mesh_step` writes the triangles of a cad3d-ir GLB scene as STEP
  (AP214, AP242) without OCCT sewing, so its time grows linearly with the
  triangle count and large meshes are no longer bound by the 20,000-triangle
  cap of `mesh_to_step`. Each mesh is written once as a part and every node
  that places it becomes an assembly component; a placement that mirrors or
  scales its mesh is written as its own part (`STEP_MESH_PLACEMENTS_BAKED`).
  The vertex sets of a mesh are welded on identical positions, triangles that
  share an edge share one `EDGE_CURVE` and are oriented consistently, and a
  part whose components all close becomes outward-oriented
  `MANIFOLD_SOLID_BREP`s (otherwise a `SHELL_BASED_SURFACE_MODEL`, reported as
  `STEP_MESH_FREE_EDGES`). Every triangle is an `ADVANCED_FACE` on a `PLANE`
  with `LINE` edges (`edge_curve="polyline"` for two-point `POLYLINE`s).
  Colours (the most common per body, the others per face) and names follow
  the GLB.
- `estimate_mesh_step` counts the triangles that would be written, the
  triangles once every placement is expanded and a rough size
  (`DIRECT_BYTES_PER_TRIANGLE`).
- `cad3d-ir-step-export --mode direct` writes GLB sources this way.
  `--max-triangles` now defaults to the 20,000 cap only for the sewn and
  tessellated modes.

### cad3d-ir-step 0.3.1

- Free edges mesh again. Wireframe IGES files (drawing curves, construction
  lines) can have edges that belong to no face. `TopExp::MapShapesAndAncestors` registers
  them with an empty face list and the edge extraction called `First()` on
  it, so the whole import failed with `Standard_NoSuchObject:
  NCollection_List::First`. Such edges now use the polygon `BRepMesh` stored
  for them, or are discretised from the curve with the same deflections.

### cad3d-ir-edrawings 0.3.0 (new)

- New workspace member `packages/cad3d-ir-edrawings`: an importer for
  eDrawings parts and assemblies (`.eprt`, `.easm`; `.edrw` drawings on
  request, 3D bodies only) through `edrawings-kit>=0.2`. The kit's display
  bundle (bodies as packed buffers, estimated placements, colours, the shown
  saved configuration, the preview image) becomes one package: placements that
  share a component name, path and matrix form occurrences, placements of the
  same bodies share a `part` product, and one GLB in millimetres shares vertex
  data between them. Coordinates keep the model's axes and are scaled by the
  stream's `model_units` (SOLIDWORKS writers store metres). Reported through
  `EDRAWINGS_*` diagnostics and statistics; MIT, like the core.

### cad3d-ir-icad 0.3.0 (new)

- New workspace member `packages/cad3d-ir-icad`: an importer for iCAD SX
  models (`.icd`) through `icadkit[preview]>=0.3.8`. Saved final bodies
  (and CSG results or native primitives when a part has none) become exact
  OCCT solids placed by the saved part frames; the package has one product per
  part record, the part tree as occurrences, one GLB visualization with meshes
  shared between identical parts, optional BREP resources, and `export_step`
  for a STEP assembly of the same solids. External references, unqualified
  versions, unconverted bodies, palette colours and the 2D views of the file
  are reported through `ICD_*` diagnostics and statistics. PolyForm
  Noncommercial, following icadkit.

## 0.3.0 — 2026-10-25

### cad3d-ir (core, IR schema 0.2.0)

- Added `cad3d_ir.mesh.read_glb` and `MeshScene`: the GLBs written by
  `GlbBuilder` are read back into nodes with world matrices, meshes and
  primitives in package coordinates. The `extras.cad3d_ir` root is recognised
  and skipped; a GLB from another writer is converted from glTF metres / Y-up
  to millimetres / Z-up. `placed_vertex_sets()` hands out positions and
  normals transformed by each placement, and the `placed_*` counts count a
  mesh once per node that places it.
- Added `cad3d_ir.exporters`: `write_stl` (binary or ASCII, face normals,
  zero-area triangles dropped and counted) and `write_obj` (one `o` per placed
  node, a shared vertex set written once, `v` / `vn` / `f`, optional `l` edge
  records, no MTL). Both take a scene or the GLB bytes and return `MeshExport`
  with the bytes, counts and bounds. `estimate_stl_bytes` and
  `estimate_obj_bytes` size an output before it is written.
- Added the `cad3d-ir export` CLI command (`--stl`, `--ascii-stl`, `--obj`,
  `--no-normals`, `--no-groups`, `--lines`).

### cad3d-ir-sldprt 0.3.0

- Requires `cad3d-ir>=0.3,<0.4`. Includes the 0.2.2 changes below, which were
  never published on their own.

### cad3d-ir-step 0.3.0

- Added `export_step`: a STEP or IGES file is read into XCAF again and written
  with `STEPCAFControl_Writer` as AP203, AP214 or AP242 in a chosen unit.
  Definition colours are copied onto component labels before writing, because
  the writer otherwise drops the surface colour of instanced shapes;
  `verify=True` reads the result back and reports `STEP_COLORS_CHANGED`.
  PMI that is not written is reported as `STEP_PMI_NOT_WRITTEN`.
- Added `mesh_to_step`: the triangles of a cad3d-ir GLB (or `MeshBody` items)
  become one sewn solid per placed body with the node names and colours
  (`MakeShapeOnMesh` → `Sewing` → `MakeSolid`, oriented and checked). Open
  shells are kept as shells and reported (`STEP_MESH_FREE_EDGES`); the result
  always carries `STEP_MESH_SOLID_FACETED`. A triangle cap (default 20,000)
  raises `MeshTooLargeError` before geometry is built. `mode="tessellated"`
  writes AP242 triangulated faces instead.
- Added the `cad3d-ir-step-export` command. OCCT's writer progress output is
  silenced while writing. Requires `cad3d-ir>=0.3,<0.4`.

## cad3d-ir-sldprt 0.2.2 — 2026-10-23

- Assemblies (`.SLDASM`) are imported by default and placed: each face table
  is joined to its component instance through the instance records of the
  display stream and moved with the component's `swTransform` (row-major 4x4
  in metres for row vectors), giving one glTF node and one IR occurrence per
  instance. Hidden instances become invisible occurrences, suppressed ones are
  left out, nested subassemblies stay at stored coordinates and are reported
  (`SLDASM_PLACEMENT_UNRESOLVED`). Verified against the STEP export of a
  four-valve manifold (median nearest-neighbour distance 0.16 mm).
- `accept_assemblies` now defaults to `True`; `False` rejects assemblies.
- The CLI gained `--no-assemblies`.

## 0.2.1 — 2026-10-23

### cad3d-ir (core, IR schema 0.2.0)

- `GlbBuilder.add_triangles` and `add_lines` accept packed little-endian
  buffers (`bytes`, `bytearray`, `memoryview`, `array.array`): `float32`
  triples for positions and normals, `uint32` for indices. Buffers are written
  without being expanded into Python objects; sequences still work and produce
  identical GLB bytes.
- `GlbBuilder.add_vertices` registers a vertex set that several primitives
  share through `vertices=`, so face groups and edge outlines of one body no
  longer duplicate positions. Shared vertices count once towards
  `vertex_count` and `bounds`.
- Index validation now reports negative indices as missing vertices for
  sequences and buffers alike.

### cad3d-ir-sldprt (new, 0.2.1)

- SOLIDWORKS part importer through sldkit 0.3: the saved display meshes become
  one GLB (shared vertex set, one TRIANGLES primitive per saved colour with
  per-face-table pick ranges, face outlines as LINES) with the STEP adapter's
  node and unit conventions. Document metadata (internal version, estimated
  release year, configuration names, custom properties, units) and the saved
  preview image (PNG, or DIB with a BMP header) are carried as source
  properties and a resource.
- Diagnostics are prefixed `SLDPRT_*`; the B-Rep is never read
  (`SLDPRT_DISPLAY_MESH_ONLY`), documents without display data keep metadata
  and preview (`SLDPRT_PREVIEW_ONLY` / `SLDPRT_NO_DISPLAY_DATA`), assemblies are
  opt-in and flagged, drawings are rejected.
- Licensed under PolyForm Noncommercial 1.0.0 by UnRobotics Inc., following
  sldkit; the core and `cad3d-ir-step` stay MIT.

## 0.2.0 — 2026-10-21

### cad3d-ir (core, IR schema 0.2.0)

- Added `Visualization` and `CadPackage.visualizations`: package- or
  configuration-scoped, display-only derived assets (currently glTF binary)
  with resource reference, bounds, derivation and statistics. Graph validation
  checks their resource and configuration references.
- Added `cad3d_ir.mesh`: a dependency-free GLB 2.0 writer (`GlbBuilder`,
  shared meshes, node tree, TRIANGLES / LINES / LINE_STRIP primitives, root
  unit and up-axis conversion), `validate_glb_bytes`, and triangle helpers.
- Added the built-in `MeshImporter` for STL (ASCII and binary) and Wavefront
  OBJ, plus the `cad3d-ir import` CLI command.
- `ImportOptions` gained `include_brep`, `mesh_linear_deflection_ratio`,
  `mesh_angular_deflection` and `mesh_include_edges`.

### cad3d-ir-step

- `include_visualization_mesh` is implemented: one `mesh` representation per
  body (optional, `body_mesh_resources`) and one package-level GLB whose node
  tree mirrors the XDE occurrences and shares meshes between occurrences of
  one definition. Face and edge pick ranges are kept in primitive `extras`.
- STEP AP203 and AP214 files are imported by default; `require_ap242=True`
  restores the strict schema gate.
- Added `IgesImporter` (IGES 5.x through `IGESCAFControl_Reader`) and header
  inspection of the IGES global section (units).
- Representation bounds use `BRepBndLib::Add` instead of the optimal box,
  which took two minutes on a 47 MB assembly.
- The CLI accepts IGES and gained `--mesh`, `--no-brep`, `--deflection-ratio`
  and `--require-ap242` (replacing `--allow-non-ap242`).
- Diagnostic codes are prefixed per format (`STEP_*`, `IGES_*`).

## 0.1.0

- Initial typed IR, validation, manifest IO, resource writer, and the STEP
  AP242/XDE reference adapter.
