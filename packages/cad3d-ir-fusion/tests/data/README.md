# Test data

`tray.f3d`, `frame.f3z`, `board.f3d`, `rack.f3z` and `stand.f3d` were assembled by
`make_fixtures.py` from the documented layouts, with the fixture builders buildf3d ships with its tests,
and hold ASM bodies written by cq-acis's analytic authoring from CadQuery
solids; no file produced by Autodesk Fusion is committed.

- `tray.f3d`: a root component `Tray` with a 40 x 30 x 2 mm `Plate`, a hidden
  body `Tool`, and three occurrences of a component `Peg` (radius 3 mm, height
  10 mm). `Peg:1` is posed by the selected row of its operation table at
  (5, 5, 2) mm, `Peg:2` is hidden by a path record, and `Peg:3` sits at its
  stored placement (35, 25, 2) mm. Lengths in the file are centimetres.
  The plate has an appearance of its own (display colour `#336699`, stored
  beside the use). The peg shows the appearance of its material (`#808080`,
  from the material library of the document), its top face has another
  appearance (`#ff0000`), and `Peg:3` has an appearance applied to its
  occurrence (`#bf8020`, from the library).
- `frame.f3z`: a root design `Frame` with the same plate and pegs that also
  places the root component of a linked design, a copy of the tray, 50 mm
  above its plate.
- `board.f3d`: the tray, named `Board`, with canvases. The root component
  has `Board Top` on the top face of the plate (unit corners, axes of 40 and
  30 mm; a 4 x 2 image whose upper right pixel is clear), `Board Bottom`
  0.01 mm under the plate (unit axes with the first one reversed, corners in
  centimetres; a 2 x 2 image without transparency) and `Lost`, whose image
  file the archive does not hold. The component `Peg` has `Label` on its top
  face (4 x 4 mm, opacity 0.5).
- `rack.f3z`: a root design `Rack` without canvases that places the board as
  its linked design, 50 mm above its plate.
- `stand.f3d`: the tray, named `Stand`, with the record of its named views:
  up is +Y and the front view looks along -Z, as in a design modelled Y up.
  The bodies are those of the tray, at the same coordinates.

The script writes the same bytes on every run except for one timestamp in
the material library of each document, so only new fixtures need to be
copied from a run.

Run the script in an environment with `cq-acis[cadquery]`, pointing it at a
buildf3d source checkout or unpacked sdist:

```sh
python make_fixtures.py /path/to/buildf3d
```
