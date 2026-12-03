# Test data

`tray.f3d` and `frame.f3z` were assembled by `make_fixtures.py` from the
documented layouts, with the fixture builders buildf3d ships with its tests,
and hold ASM bodies written by cq-acis's analytic authoring from CadQuery
solids; no file produced by Autodesk Fusion is committed.

- `tray.f3d`: a root component `Tray` with a 40 x 30 x 2 mm `Plate`, a hidden
  body `Tool`, and three occurrences of a component `Peg` (radius 3 mm, height
  10 mm). `Peg:1` is posed by the selected row of its operation table at
  (5, 5, 2) mm, `Peg:2` is hidden by a path record, and `Peg:3` sits at its
  stored placement (35, 25, 2) mm. Lengths in the file are centimetres.
- `frame.f3z`: a root design `Frame` with the same plate and pegs that also
  places the root component of a linked design, a copy of the tray, 50 mm
  above its plate.

Run the script in an environment with `cq-acis[cadquery]`, pointing it at a
buildf3d source checkout or unpacked sdist:

```sh
python make_fixtures.py /path/to/buildf3d
```
