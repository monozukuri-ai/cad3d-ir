# Test data

Every model here is written by `make_fixtures.py`: polyhedra with planar
faces in the record layout of save format 700, with the attributes writers
attach for names and colours, and one ShapeManager binary that cq-acis's
analytic authoring writes from a CadQuery solid. No file produced by a CAD
system is committed.

- `plate.sat`: two solids in millimetres. `Plate` (40 x 30 x 10, named by a
  plain name attribute, display colour `#336699`, its top face `#ff0000`
  written with integer channels) and an unnamed post (10 x 10 x 20) stored at
  the origin and moved onto the plate by the transform of its body.
- `sheets.sat`: a square of one double-sided face (colour number 1), a box
  without its top (five single-sided faces, true colour `#0080ff`) and a body
  whose shell holds no face.
- `metres.sat`: a 0.04 x 0.03 x 0.01 box of a model in metres, named `ベース`
  under the key `ATTRIB_XACIS_NAME` (UTF-8).
- `unitless.sat`: a 5 x 6 x 7 box in save format 800, which no file was
  verified for, with a header that states no unit (-1).
- `broken.sat`: a box whose top face lies on a surface type the converter
  does not know.
- `touching.sat`: two 10 mm cubes in one shell that share one edge, so four
  faces meet there.
- `wire.sat`: a model whose only body holds no face.
- `block.smb`: a 12 x 8 x 5 box as ShapeManager binary (save format 23200,
  10 mm per unit), written with `python make_fixtures.py --binary`.
