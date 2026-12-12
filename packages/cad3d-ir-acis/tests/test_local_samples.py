"""Optional check against local ACIS models (never committed).

Set ``CAD3D_IR_ACIS_SAMPLES`` to a directory of SAT, SAB, SMT and SMB files to
run it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from cad3d_ir.mesh import validate_glb_bytes

from cad3d_ir_acis import AcisImporter, AcisLimits, sniff

SAMPLES = os.environ.get("CAD3D_IR_ACIS_SAMPLES")
SUFFIXES = {".sat", ".sab", ".smt", ".smb"}


@pytest.mark.skipif(not SAMPLES, reason="CAD3D_IR_ACIS_SAMPLES is not set")
def test_local_samples_import_and_validate(tmp_path: Path) -> None:
    root = Path(SAMPLES or "")
    paths = sorted(
        path
        for path in root.rglob("*")
        if path.suffix.lower() in SUFFIXES and path.is_file()
    )
    assert paths, "no ACIS models found"
    for index, path in enumerate(paths):
        with path.open("rb") as stream:
            if sniff(stream.read(4096)) is None:
                continue
        output = tmp_path / f"sample-{index}"
        result = AcisImporter(limits=AcisLimits(seconds=120.0)).import_file(
            path,
            options=ImportOptions(
                include_visualization_mesh=True, include_brep=False, strict=False
            ),
            resources=DirectoryResourceWriter(output),
        )
        validate_package(result.package, resource_root=output)
        statistics = result.statistics
        assert statistics["bodies"] == (
            statistics["bodies_converted"]
            + statistics["bodies_sheet"]
            + statistics["bodies_faces_only"]
            + statistics["bodies_wire"]
            + statistics["bodies_unsupported"]
            + statistics["bodies_failed"]
            + statistics["bodies_skipped"]
        ), path
        for visualization in result.package.visualizations:
            resource = next(
                item
                for item in result.package.resources
                if item.id == visualization.resource_id
            )
            report = validate_glb_bytes((output / resource.uri).read_bytes())
            assert report.valid, (path, report.errors)
