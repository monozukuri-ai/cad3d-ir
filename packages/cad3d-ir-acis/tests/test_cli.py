from __future__ import annotations

import json
from pathlib import Path

from cad3d_ir_acis.cli import main

from .conftest import needs_kit


@needs_kit
def test_cli_writes_manifest_diagnostics_and_step(
    plate_path: Path, tmp_path: Path, capsys
) -> None:
    output = tmp_path / "package"
    diagnostics = tmp_path / "diagnostics.json"
    step = tmp_path / "plate.step"
    assert (
        main(
            [
                str(plate_path),
                str(output),
                "--diagnostics",
                str(diagnostics),
                "--step",
                str(step),
                "--brep",
            ]
        )
        == 0
    )
    captured = capsys.readouterr().out
    assert "2 of 2 bodies shown (2 solids)" in captured
    assert "2 solids, 0 bodies as faces, 0 skipped" in captured
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "cad3d-ir"
    assert any(r["uri"].endswith(".glb") for r in manifest["resources"])
    assert any(r["uri"].endswith(".brep") for r in manifest["resources"])
    payload = json.loads(diagnostics.read_text(encoding="utf-8"))
    assert payload["statistics"]["source_format"] == "sat"
    assert payload["statistics"]["kind"] == "sat"
    assert {d["code"] for d in payload["diagnostics"]} >= {"ACIS_EXACT_BREP"}
    assert step.stat().st_size > 0
    assert main([str(plate_path), str(output)]) == 2
    assert main([str(plate_path), str(output), "--overwrite", "--no-mesh"]) == 0


@needs_kit
def test_cli_reports_a_file_that_is_not_a_model(tmp_path: Path, capsys) -> None:
    path = tmp_path / "board.smb"
    path.write_bytes(b"G04 mask*\n%FSLAX25Y25*%\n")
    assert main([str(path), str(tmp_path / "package")]) == 1
    assert "not an ACIS model" in capsys.readouterr().err


@needs_kit
def test_cli_takes_a_time_limit(plate_path: Path, tmp_path: Path, capsys) -> None:
    assert main([str(plate_path), str(tmp_path / "package"), "--seconds", "600"]) == 0
    assert "2 of 2 bodies shown" in capsys.readouterr().out
