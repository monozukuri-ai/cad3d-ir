from __future__ import annotations

import json
from pathlib import Path

from cad3d_ir_fusion.cli import main

from .conftest import needs_kit


@needs_kit
def test_cli_writes_manifest_diagnostics_and_step(
    tray_path: Path, tmp_path: Path, capsys
) -> None:
    output = tmp_path / "package"
    diagnostics = tmp_path / "diagnostics.json"
    step = tmp_path / "tray.step"
    assert (
        main(
            [
                str(tray_path),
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
    assert "2 of 2 bodies converted" in captured
    assert "3 placed bodies, 0 skipped" in captured
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "cad3d-ir"
    assert any(r["uri"].endswith(".glb") for r in manifest["resources"])
    assert any(r["uri"].endswith(".brep") for r in manifest["resources"])
    payload = json.loads(diagnostics.read_text(encoding="utf-8"))
    assert payload["statistics"]["source_format"] == "f3d"
    assert {d["code"] for d in payload["diagnostics"]} >= {"FUSION_EXACT_BREP"}
    assert step.stat().st_size > 0
    assert main([str(tray_path), str(output)]) == 2
    assert main([str(tray_path), str(output), "--overwrite", "--no-mesh"]) == 0


@needs_kit
def test_cli_reports_failures(tmp_path: Path, tray_path: Path, capsys) -> None:
    assert main([str(tmp_path / "missing.f3d"), str(tmp_path / "out")]) == 1
    assert "error:" in capsys.readouterr().err
    damaged = tmp_path / "damaged.f3d"
    damaged.write_bytes(tray_path.read_bytes()[:2048])
    assert main([str(damaged), str(tmp_path / "out2"), "--strict"]) == 1
    assert "unreadable archive" in capsys.readouterr().err
