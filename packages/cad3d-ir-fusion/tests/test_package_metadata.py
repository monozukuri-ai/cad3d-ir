from __future__ import annotations

from importlib.metadata import metadata, version
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib

import cad3d_ir_fusion

ADAPTER_ROOT = Path(__file__).parents[1]
REPOSITORY_ROOT = ADAPTER_ROOT.parents[1]


def test_adapter_depends_on_core_step_and_the_readers_only_in_this_direction() -> None:
    adapter = tomllib.loads(
        (ADAPTER_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    core = tomllib.loads(
        (REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    dependencies = adapter["project"]["dependencies"]
    assert any(item.startswith("cad3d-ir>=") for item in dependencies)
    assert any(item.startswith("cad3d-ir-step>=0.4.3") for item in dependencies)
    # Canvases arrive with buildf3d 0.4.
    assert any(item.startswith("buildf3d>=0.4") for item in dependencies)
    # The OCCT extra only: the adapter must not pull CadQuery in. The faces of
    # a body that does not close arrive with cq-acis 0.4.7.
    assert any(item.startswith("cq-acis[occt]>=0.4.8") for item in dependencies)
    assert all("cadquery]" not in item for item in dependencies)
    assert all("fusion" not in item for item in core["project"]["dependencies"])
    assert all("buildf3d" not in item for item in core["project"]["dependencies"])
    assert adapter["project"]["license"] == "MIT"
    assert adapter["project"]["version"] == cad3d_ir_fusion.__version__


def test_adapter_is_a_workspace_member() -> None:
    core = tomllib.loads(
        (REPOSITORY_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert "packages/cad3d-ir-fusion" in core["tool"]["uv"]["workspace"]["members"]


def test_distribution_metadata_carries_the_mit_license() -> None:
    distribution = metadata("cad3d-ir-fusion")
    assert version("cad3d-ir-fusion") == cad3d_ir_fusion.__version__
    assert distribution["License-Expression"] == "MIT"
    assert "LICENSE" in (distribution.get_all("License-File") or [])
