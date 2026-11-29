"""Repeated sub-assemblies and external file references of a STEP assembly."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from cad3d_ir import CadPackage, DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from synthetic import EXTERNAL_PART_FILES, nested_document, write_step

from cad3d_ir_step import StepImporter


def _import(path: Path, out: Path):
    return StepImporter(body_mesh_resources=False).import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(out),
    )


def _placements(package: CadPackage) -> int:
    """Component placements reached by walking the product graph from its roots."""
    configurations = {item.id: item for item in package.configurations}
    occurrences = {item.id: item for item in package.occurrences}
    count = 0
    pending = [root.configuration_id for root in package.roots]
    while pending:
        configuration = configurations[pending.pop()]
        for occurrence_id in configuration.occurrence_ids:
            count += 1
            pending.append(occurrences[occurrence_id].configuration_id)
    return count


def _glb_nodes(path: Path) -> list[dict]:
    payload = path.read_bytes()
    (length,) = struct.unpack_from("<I", payload, 12)
    return json.loads(payload[20 : 20 + length])["nodes"]


def _visualization_path(package: CadPackage, out: Path) -> Path:
    resource_id = package.visualizations[0].resource_id
    resource = next(item for item in package.resources if item.id == resource_id)
    return out / resource.uri


def test_reused_subassembly_lists_its_components_once(tmp_path: Path) -> None:
    source = tmp_path / "nested.step"
    write_step(nested_document(), source)
    out = tmp_path / "out"

    result = _import(source, out)
    package = result.package
    validate_package(package, resource_root=out)

    # Seven placements are written in the file. SubA is placed twice, so the
    # expanded assembly has eleven; the sub-assembly's own configuration still
    # lists its three components once.
    assert len(package.occurrences) == 7
    assert result.statistics["occurrences"] == 7
    products = {product.name: product for product in package.product_definitions}
    sub_configuration = next(
        item
        for item in package.configurations
        if item.product_id == products["SubA"].id
    )
    occurrences = {item.id: item for item in package.occurrences}
    assert [occurrences[item].name for item in sub_configuration.occurrence_ids] == [
        "Bolt:1",
        "Bolt:2",
        "Inner:1",
    ]
    assert _placements(package) == 11

    # The visualization places every expanded component: the conversion root,
    # the root product and eleven placements. A component of the repeated
    # sub-assembly carries the same occurrence id under both placements.
    nodes = _glb_nodes(_visualization_path(package, out))
    placed = [node["extras"]["id"] for node in nodes[2:]]
    assert len(nodes) == 13
    assert len(placed) == 11
    assert set(placed) == set(occurrences)
    assert sorted(placed.count(item) for item in set(placed)) == [1, 1, 1, 2, 2, 2, 2]
    assert package.visualizations[0].statistics["triangles"] > 0


def test_external_references_are_reported_and_not_opened(tmp_path: Path) -> None:
    source = tmp_path / "main.step"
    write_step(nested_document(), source, schema="AP214CD", part_prefix="part_")
    # The part files sit right beside the main file, where OCCT would look.
    assert all((tmp_path / name).is_file() for name in EXTERNAL_PART_FILES)
    out = tmp_path / "out"

    result = _import(source, out)
    package = result.package
    validate_package(package, resource_root=out)

    document = package.source_documents[0]
    assert [item.name for item in document.dependencies] == list(EXTERNAL_PART_FILES)
    assert [item.uri for item in document.dependencies] == list(EXTERNAL_PART_FILES)
    assert {item.kind for item in document.dependencies} == {"component"}
    assert all(item.target_document_id is None for item in document.dependencies)
    assert result.statistics["external_references"] == 3

    diagnostic = next(
        item
        for item in result.diagnostics
        if item.code == "STEP_EXTERNAL_REFERENCES_NOT_READ"
    )
    assert diagnostic.severity == "warning"
    assert diagnostic.action == "unresolved"
    assert diagnostic.details == {
        "count": 3,
        "references": list(EXTERNAL_PART_FILES),
    }

    # The structure is there; the geometry kept in the other files is not.
    assert result.statistics["products"] == 6
    assert _placements(package) == 11
    assert package.visualizations[0].statistics["triangles"] == 0
    assert "STEP_MESH_EMPTY_DEFINITIONS" in {item.code for item in result.diagnostics}


@pytest.mark.parametrize("form", ["absolute", "parent", "windows"])
def test_external_references_elsewhere_are_not_followed(
    tmp_path: Path, form: str
) -> None:
    parts = tmp_path / "parts"
    parts.mkdir()
    write_step(
        nested_document(), parts / "main.step", schema="AP214CD", part_prefix="part_"
    )
    upload = tmp_path / "upload" / "inner"
    upload.mkdir(parents=True)
    prefix = {
        "absolute": f"{parts.as_posix()}/",
        "parent": "../../parts/",
        "windows": "C:\\\\Users\\\\someone\\\\assembly\\\\",
    }[form]
    text = (parts / "main.step").read_text(encoding="utf-8")
    for name in EXTERNAL_PART_FILES:
        text = text.replace(f"'{name}'", f"'{prefix}{name}'")
    source = upload / "main.step"
    source.write_text(text, encoding="utf-8")
    out = tmp_path / "out"

    result = _import(source, out)

    document = result.package.source_documents[0]
    declared = prefix.replace("\\\\", "\\")
    assert [item.uri for item in document.dependencies] == [
        f"{declared}{name}" for name in EXTERNAL_PART_FILES
    ]
    # Only the file names are shown; the directories stay in the dependency record.
    assert [item.name for item in document.dependencies] == list(EXTERNAL_PART_FILES)
    diagnostic = next(
        item
        for item in result.diagnostics
        if item.code == "STEP_EXTERNAL_REFERENCES_NOT_READ"
    )
    assert diagnostic.details["references"] == list(EXTERNAL_PART_FILES)
    assert result.package.visualizations[0].statistics["triangles"] == 0


def test_self_contained_file_declares_no_external_references(
    fixtures_dir: Path, tmp_path: Path
) -> None:
    result = _import(fixtures_dir / "reference-assembly.step", tmp_path)

    assert result.package.source_documents[0].dependencies == []
    assert result.statistics["external_references"] == 0
    assert "STEP_EXTERNAL_REFERENCES_NOT_READ" not in {
        item.code for item in result.diagnostics
    }
    assert result.package.visualizations[0].statistics["triangles"] > 0
