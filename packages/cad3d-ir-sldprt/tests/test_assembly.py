from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter, validate_package
from cad3d_ir.importers import ImportOptions
from cad3d_ir.mesh import read_glb, validate_glb_bytes

from cad3d_ir_sldprt import SldprtImporter, SldprtReadError
from cad3d_ir_sldprt.assembly import (
    assembly_name,
    display_records,
    instance_records,
    mfc_strings,
    multiply,
    parse_component_tree,
    transform_from_tokens,
)
from tests.synthetic import (
    QUAD,
    TRIANGLE,
    assembly_document,
    display_record_assembly_document,
    face_tessellation_assembly_document,
    mfc_string,
    record_block,
)

# 90 度 Z 回転 + 平行移動 (0.01, 0.02, 0.003) m、行ベクトル規約の 16 トークン
ROTATED = "0 1 0 0 -1 0 0 0 0 0 1 0 0.01 0.02 0.003 1"
SHIFTED = "1 0 0 0 0 1 0 0 0 0 1 0 0.1 0 0 1"
# 90 度 Z 回転 + (0, 0.05, 0) m: 子の (0.002, 0, 0) は (0, 0.052, 0) に写る
LIFTED = "0 1 0 0 -1 0 0 0 0 0 1 0 0 0.05 0 1"
BOLT_OFFSET = "1 0 0 0 0 1 0 0 0 0 1 0 0.002 0 0 1"
BOLT_OFFSET_2 = "1 0 0 0 0 1 0 0 0 0 1 0 0.004 0 0 1"


def _json_chunk(payload: bytes) -> dict:
    length = struct.unpack_from("<I", payload, 12)[0]
    return json.loads(payload[20 : 20 + length].decode("utf-8"))


def test_transform_tokens_become_a_column_vector_matrix_in_millimetres() -> None:
    matrix = transform_from_tokens(ROTATED.split())
    assert matrix is not None
    assert matrix[0] == (0.0, -1.0, 0.0, 10.0)
    assert matrix[1] == (1.0, 0.0, 0.0, 20.0)
    assert matrix[2] == (0.0, 0.0, 1.0, 3.0)
    assert matrix[3] == (0.0, 0.0, 0.0, 1.0)
    assert transform_from_tokens(["1"] * 15) is None
    assert transform_from_tokens(["x"] * 16) is None
    assert transform_from_tokens(None) is None


def test_instance_records_follow_the_stream_strings() -> None:
    data = (
        b"\x00\x01"
        + b"uoTempAssemblySHDData_c"
        + mfc_string("Top")
        + b"junk"
        + mfc_string("Plate-1@Top")
        + bytes(8)
        + mfc_string("Bolt-2@Sub-1@Top")
        + mfc_string("Other-3@Elsewhere")
        + mfc_string("no instance")
    )
    assert [text for _, text in mfc_strings(data)][:2] == ["Top", "Plate-1@Top"]
    assert assembly_name(data) == "Top"
    records = instance_records(data, "Top")
    assert [(r.name, r.number, r.nested) for r in records] == [
        ("Plate", 1, False),
        ("Bolt", 2, True),
    ]
    assert records[0].offset < records[1].offset


def test_display_records_read_paths_placements_and_documents() -> None:
    def block(tokens: str, name: str, kind: str = "SLDPRT") -> bytes:
        return record_block(
            tokens, configuration="Default", name=name, file=f"C:\\Work\\{name}.{kind}"
        )

    scaled = b"\x00" + struct.pack("<4d", 0.0, 0.0, 0.0, 2.0)
    skewed = b"\x01" + struct.pack(
        "<13d", 1.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0
    )
    data = (
        b"uoTempAssemblySHDData_c"
        # No name string after the header: the first string is the first record.
        + mfc_string("Plate-1@Top")
        + block(ROTATED, "Plate")
        + mfc_string("Sub-1@Top")
        + block(LIFTED, "Sub", "SLDASM")
        + mfc_string("Sub-1@Top/Bolt-2@Sub")
        + block(SHIFTED, "Bolt")
        + mfc_string("Other-3@Elsewhere")
        + mfc_string("Scaled-1@Top")
        + scaled
        + mfc_string("Skewed-1@Top")
        + skewed
        + mfc_string("Marker-9@Top")
        + b"\x07"
    )
    name, records = display_records(data)
    assert name == "Top" and assembly_name(data) == "Top"
    by_path = {record.path: record for record in records}
    assert list(by_path) == [
        "Plate-1@Top",
        "Sub-1@Top",
        "Sub-1@Top/Bolt-2@Sub",
        "Scaled-1@Top",
        "Skewed-1@Top",
        "Marker-9@Top",
    ]

    plate = by_path["Plate-1@Top"]
    assert plate.chain == (("Plate", 1),) and not plate.nested and plate.label is None
    assert plate.matrix == transform_from_tokens(ROTATED.split())
    assert plate.definition == ("c:\\work\\plate.sldprt", "Default")
    assert plate.kind == "part"

    sub = by_path["Sub-1@Top"]
    assert sub.kind == "assembly" and sub.definition == (
        "c:\\work\\sub.sldasm",
        "Default",
    )

    bolt = by_path["Sub-1@Top/Bolt-2@Sub"]
    assert (bolt.name, bolt.number, bolt.nested) == ("Bolt", 2, True)
    assert bolt.chain == (("Sub", 1), ("Bolt", 2)) and bolt.label == "Sub-1/Bolt-2"
    # No rotation is stored for a pure translation; the matrix is still complete.
    assert bolt.matrix == transform_from_tokens(SHIFTED.split())

    # A scale other than one, a matrix that is not a rotation and an unknown
    # flag are not read as placements; a record without a file names no document.
    assert by_path["Scaled-1@Top"].matrix is None
    assert by_path["Skewed-1@Top"].matrix is None
    marker = by_path["Marker-9@Top"]
    assert marker.matrix is None and marker.definition is None and marker.kind is None


def _import_assembly(path: Path, output: Path):
    return SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )


def _paths(package) -> dict:
    """Occurrences by their path below the root assembly (``Sub-1/Bolt-1``)."""
    products = {p.id: p for p in package.product_definitions}
    configurations = {c.id: c for c in package.configurations}
    occurrences = {o.id: o for o in package.occurrences}
    found: dict = {}

    def walk(product_id: str, prefix: str) -> None:
        configuration = configurations[products[product_id].default_configuration_id]
        for occurrence_id in configuration.occurrence_ids:
            occurrence = occurrences[occurrence_id]
            found[prefix + occurrence.name] = occurrence
            walk(occurrence.product_id, f"{prefix}{occurrence.name}/")

    walk(package.roots[0].product_id, "")
    assert len(found) == len(package.occurrences)  # every occurrence is reachable
    return found


def _node_paths(document: dict) -> dict:
    """GLB nodes by their path below the root node."""
    found: dict = {}

    def walk(index: int, prefix: str) -> None:
        node = document["nodes"][index]
        found[prefix + node["name"]] = node
        for child in node.get("children", []):
            walk(child, f"{prefix}{node['name']}/")

    for child in document["nodes"][0].get("children", []):
        walk(child, "")
    return found


def _visualization_payload(package, output: Path) -> bytes:
    [visualization] = package.visualizations
    resource = next(r for r in package.resources if r.id == visualization.resource_id)
    return (output / resource.uri).read_bytes()


def test_display_list_records_place_nested_and_repeated_components(
    tmp_path: Path,
) -> None:
    bolts = [
        {"name": "Bolt", "number": 1, "transform": BOLT_OFFSET, "points": TRIANGLE},
        {"name": "Bolt", "number": 2, "transform": BOLT_OFFSET_2, "points": None},
    ]
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD},
                # The same part again: a record, a placement, no tables.
                {"name": "Plate", "number": 2, "transform": SHIFTED, "points": None},
                {"name": "Sub", "number": 1, "transform": LIFTED, "children": bolts},
                # The sub-assembly again: none of its records has tables.
                {
                    "name": "Sub",
                    "number": 2,
                    "transform": SHIFTED,
                    "children": [{**bolt, "points": None} for bolt in bolts],
                },
                {"name": "Lid", "number": 1, "hidden": True, "points": QUAD},
                {"name": "Spare", "number": 1, "suppressed": True, "points": None},
                {"name": "Pattern", "number": 3, "marker": True},
            ]
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    package = result.package
    validate_package(package, resource_root=output)

    assert package.metadata["assembly_name"] == "Frame"
    assert package.metadata["placement_source"] == "display_lists"
    occurrences = _paths(package)
    assert list(occurrences) == [
        "Plate-1",
        "Plate-2",
        "Sub-1",
        "Sub-1/Bolt-1",
        "Sub-1/Bolt-2",
        "Sub-2",
        "Sub-2/Bolt-1",
        "Sub-2/Bolt-2",
        "Lid-1",
    ]
    assert occurrences["Lid-1"].visible is False
    # A component placed more than once is one product: the plate twice, the
    # bolt four times. A sub-assembly is a product of its own per placement
    # (its instances are placed in the root assembly's coordinates).
    products = {p.id: p for p in package.product_definitions}
    assert occurrences["Plate-1"].product_id == occurrences["Plate-2"].product_id
    assert (
        len(
            {
                occurrences[f"Sub-{s}/Bolt-{b}"].product_id
                for s in (1, 2)
                for b in (1, 2)
            }
        )
        == 1
    )
    assert sorted(p.name for p in products.values()) == [
        "Bolt",
        "Frame",
        "Lid",
        "Plate",
        "Sub",
        "Sub",
    ]
    assert products[occurrences["Sub-1"].product_id].kind == "assembly"
    assert occurrences["Sub-1"].product_id != occurrences["Sub-2"].product_id
    identity = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0))
    assert occurrences["Sub-1"].transform.matrix[:3] == identity
    assert len(package.bodies) == 2  # the plate and the bolt (the lid is hidden)

    def translation(name: str) -> tuple[float, ...]:
        return tuple(round(row[3], 6) for row in occurrences[name].transform.matrix[:3])

    assert translation("Plate-2") == (100.0, 0.0, 0.0)
    # Sub-1 turns its children a quarter turn about Z and lifts them 50 mm in Y.
    assert translation("Sub-1/Bolt-1") == (0.0, 52.0, 0.0)
    assert translation("Sub-1/Bolt-2") == (0.0, 54.0, 0.0)
    assert occurrences["Sub-1/Bolt-1"].transform.matrix[1][0] == 1.0
    assert translation("Sub-2/Bolt-1") == (102.0, 0.0, 0.0)
    assert translation("Sub-2/Bolt-2") == (104.0, 0.0, 0.0)

    payload = _visualization_payload(package, output)
    report = validate_glb_bytes(payload)
    assert report.valid, report.errors
    document = _json_chunk(payload)
    nodes = _node_paths(document)
    # The GLB nests the nodes the way the product structure does.
    assert list(nodes) == [name for name in occurrences if name != "Lid-1"]
    assert {name: node["extras"]["id"] for name, node in nodes.items()} == {
        name: occurrences[name].id for name in nodes
    }
    assert "mesh" not in nodes["Sub-1"] and "matrix" not in nodes["Sub-1"]
    # One mesh per part document: every repeat points at its first instance's.
    assert len(document["meshes"]) == 2
    assert nodes["Plate-2"]["mesh"] == nodes["Plate-1"]["mesh"]
    assert (
        nodes["Sub-1/Bolt-2"]["mesh"]
        == nodes["Sub-2/Bolt-1"]["mesh"]
        == nodes["Sub-2/Bolt-2"]["mesh"]
        == nodes["Sub-1/Bolt-1"]["mesh"]
    )
    assert "(unplaced)" not in " ".join(nodes)
    scene = read_glb(payload)
    assert scene.placed_triangle_count == 2 * 2 + 4 * 1

    # The bounds are those of the placed assembly, not of the tables as stored.
    [visualization] = package.visualizations
    assert visualization.bounds is not None
    assert visualization.bounds.min == pytest.approx((-2.0, 0.0, 0.0), abs=1e-4)
    assert visualization.bounds.max == pytest.approx((106.0, 56.0, 0.0), abs=1e-4)

    assert package.metadata["placed_instances"] == 7
    assert package.metadata["nested_placed_instances"] == 4
    assert package.metadata["repeated_instances"] == 4
    statistics = result.statistics
    assert statistics["occurrences"] == 9  # seven instances and two sub-assemblies
    assert statistics["parts"] == 3 and statistics["subassemblies"] == 2
    assert statistics["hidden_instances"] == 1
    assert statistics["suppressed_instances"] == 1
    assert statistics["unplaced_parts"] == 0
    assert statistics["components_without_display"] == 0
    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS" in codes
    assert "SLDASM_COMPONENTS_SKIPPED" in codes
    assert not codes & {
        "SLDASM_PLACEMENT_UNRESOLVED",
        "SLDASM_COMPONENTS_WITHOUT_DISPLAY",
        "SLDPRT_ASSEMBLY_PLACEMENT_UNVERIFIED",
    }
    placed = next(
        item
        for item in result.diagnostics
        if item.code == "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS"
    )
    assert placed.details == {
        "instances": 7,
        "components": 6,  # the six top-level components of the root assembly
        "nested": 4,
        "repeated": 4,
        "source": "display_lists",
    }


def test_display_list_record_without_readable_placement_uses_the_tree(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {
                    "name": "Plate",
                    "number": 1,
                    "transform": ROTATED,
                    "points": QUAD,
                    "readable": False,
                },
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "transform": BOLT_OFFSET,
                            "points": TRIANGLE,
                            "readable": False,
                        }
                    ],
                },
            ],
            name_after_header=True,
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    occurrences = _paths(result.package)
    assert set(occurrences) == {"Plate-1", "Sub-1", "Sub-1/Bolt-1"}
    assert occurrences["Plate-1"].transform.matrix == transform_from_tokens(
        ROTATED.split()
    )
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert tuple(round(row[3], 6) for row in bolt[:3]) == (0.0, 52.0, 0.0)
    assert result.statistics["unplaced_parts"] == 0
    assert result.statistics["nested_placed_instances"] == 1


def test_repeats_share_tables_only_within_one_configuration(tmp_path: Path) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {"name": "Pin", "number": 1, "configuration": "Long", "points": QUAD},
                {
                    "name": "Pin",
                    "number": 2,
                    "configuration": "Short",
                    "transform": SHIFTED,
                    "points": TRIANGLE,
                },
                {
                    "name": "Pin",
                    "number": 3,
                    "configuration": "Long",
                    "transform": ROTATED,
                    "points": None,
                },
                # No instance of this part was saved with tables.
                {"name": "Ghost", "number": 1, "points": None},
            ]
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    document = _json_chunk(_visualization_payload(result.package, output))
    nodes = {n["name"]: n for n in document["nodes"]}
    assert set(nodes) == {"Frame", "Pin-1", "Pin-2", "Pin-3"}
    assert nodes["Pin-3"]["mesh"] == nodes["Pin-1"]["mesh"] != nodes["Pin-2"]["mesh"]
    assert result.statistics["repeated_instances"] == 1

    assert result.statistics["components_without_display"] == 1
    missing = next(
        item
        for item in result.diagnostics
        if item.code == "SLDASM_COMPONENTS_WITHOUT_DISPLAY"
    )
    assert missing.severity == "warning"
    assert missing.details == {"count": 1, "source": "display_lists", "all": False}
    # The component stays in the product structure, without a body or a node.
    package = result.package
    ghost = next(o for o in package.occurrences if o.name == "Ghost-1")
    configuration = next(
        c for c in package.configurations if c.id == ghost.configuration_id
    )
    assert configuration.body_ids == [] and ghost.visible is True
    assert result.statistics["placed_instances"] == 3


def test_assembly_instances_are_placed_with_their_transforms(tmp_path: Path) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD},
                {"name": "Pin", "number": 1, "transform": ROTATED, "points": TRIANGLE},
                {"name": "Lid", "number": 1, "hidden": True, "points": QUAD},
                {"name": "Spare", "number": 2, "suppressed": True, "points": None},
            ]
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)

    assert package.metadata["assembly_name"] == "Frame"
    assert package.metadata["placed_instances"] == 3
    products = {p.name: p for p in package.product_definitions}
    assert products["Frame"].kind == "assembly"
    assert {"Plate", "Pin", "Lid"} <= set(products) and "Spare" not in products
    occurrences = {o.name: o for o in package.occurrences}
    assert set(occurrences) == {"Plate-1", "Pin-1", "Lid-1"}
    assert occurrences["Pin-1"].transform.matrix[0][3] == 10.0
    assert occurrences["Pin-1"].transform.matrix[1][0] == 1.0
    assert occurrences["Lid-1"].visible is False
    [root_configuration] = [
        c for c in package.configurations if c.product_id == products["Frame"].id
    ]
    assert set(root_configuration.occurrence_ids) == {o.id for o in package.occurrences}
    assert root_configuration.body_ids == []  # 根に残る表は無い
    body_names = {b.name for b in package.bodies}
    assert body_names == {"Plate-1 body", "Pin-1 body"}

    [visualization] = package.visualizations
    assert visualization.statistics["nodes"] == 3  # 根 + Plate + Pin(Lid は非表示)
    assert visualization.statistics["triangles"] == 3
    resource = next(r for r in package.resources if r.id == visualization.resource_id)
    payload = (output / resource.uri).read_bytes()
    report = validate_glb_bytes(payload)
    assert report.valid, report.errors
    document = _json_chunk(payload)
    nodes = {n["name"]: n for n in document["nodes"]}
    assert "Pin-1" in nodes and "matrix" in nodes["Pin-1"]
    pin = nodes["Pin-1"]["matrix"]
    assert pin[0:3] == [0.0, 1.0, 0.0] and pin[12:15] == [10.0, 20.0, 3.0]
    assert "matrix" not in nodes["Plate-1"]
    assert nodes["Pin-1"]["extras"]["id"] == occurrences["Pin-1"].id
    primitives = document["meshes"][1]["primitives"]
    assert primitives[0]["extras"]["ranges"] == [[2, 0, 3]]  # pick id は表の通し番号

    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS" in codes
    assert "SLDASM_COMPONENTS_SKIPPED" in codes
    assert "SLDPRT_ASSEMBLY_PLACEMENT_UNVERIFIED" not in codes
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in codes
    assert result.statistics["occurrences"] == 3 and result.statistics["parts"] == 3
    assert result.statistics["hidden_instances"] == 1
    assert result.statistics["unplaced_parts"] == 0


def test_component_tree_index_and_matrix_composition() -> None:
    xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<swSolidWorks xmlns="http://www.solidworks.com/sw2003/schema">'
        b'<swModelList><swModel id="8" swName="Sub">'
        b'<swReference swName="Bolt" swReferenceNumber="1" swModelRef="11" '
        b'swTransform="' + BOLT_OFFSET.encode() + b'" swHidden="YES"/>'
        b'<swReference swName="Bolt" swReferenceNumber="x"/>'
        b"</swModel></swModelList></swSolidWorks>"
    )
    tree = parse_component_tree(xml)
    assert set(tree.references) == {("8", "Bolt", 1)}
    bolt = tree.references[("8", "Bolt", 1)]
    assert (bolt.model_ref, bolt.hidden, bolt.suppressed) == ("11", True, False)
    # 参照を持つ唯一の模型が根になる
    assert [leaf.label for leaf in tree.leaves] == ["Bolt-1"]
    assert parse_component_tree(b"<broken").references == {}

    lifted = transform_from_tokens(LIFTED.split())
    offset = transform_from_tokens(bolt.tokens)
    assert lifted is not None and offset is not None
    composed = multiply(lifted, offset)
    # 子の原点 (0.002, 0, 0) m → 親で 90 度回して (0, 0.05, 0) m 持ち上げる
    assert (composed[0][3], composed[1][3], composed[2][3]) == pytest.approx(
        (0.0, 52.0, 0.0)
    )
    assert composed[0][1] == -1.0 and composed[1][0] == 1.0


def test_face_tessellation_assembly_places_repeats_and_nested_parts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD},
                {"name": "Pin", "number": 1, "transform": ROTATED, "points": TRIANGLE},
                {
                    "name": "Pin",
                    "number": 2,
                    "transform": SHIFTED,
                    "repeat_of": ("Pin", 1),
                },
                {"name": "Lid", "number": 1, "hidden": True, "points": None},
            ],
            subassemblies=[
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "transform": BOLT_OFFSET,
                            "points": QUAD,
                        },
                        {
                            "name": "Bolt",
                            "number": 2,
                            "transform": BOLT_OFFSET_2,
                            "repeat_of": ("Bolt", 1),
                        },
                    ],
                }
            ],
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True, include_brep=False),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)

    assert package.metadata["assembly_name"] == "Frame"
    assert package.metadata["placement_source"] == "face_tessellations"
    assert package.metadata["placed_instances"] == 5
    assert package.metadata["nested_placed_instances"] == 2
    products = {p.name: p for p in package.product_definitions}
    assert products["Frame"].kind == "assembly"
    assert {"Plate", "Pin", "Bolt", "Lid"} <= set(products)
    occurrences = _paths(package)
    assert list(occurrences) == [
        "Plate-1",
        "Pin-1",
        "Pin-2",
        "Lid-1",
        "Sub-1",
        "Sub-1/Bolt-1",
        "Sub-1/Bolt-2",
    ]
    # The repeated pin and the repeated bolt are one product each.
    assert occurrences["Pin-1"].product_id == occurrences["Pin-2"].product_id
    assert (
        occurrences["Sub-1/Bolt-1"].product_id == occurrences["Sub-1/Bolt-2"].product_id
    )
    assert products["Sub"].kind == "assembly"
    # A hidden occurrence without tables stays in the structure, hidden.
    assert occurrences["Lid-1"].visible is False
    assert occurrences["Pin-1"].transform.matrix[0][3] == 10.0
    assert occurrences["Pin-2"].transform.matrix[0][3] == pytest.approx(100.0)
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert (bolt[0][3], bolt[1][3], bolt[2][3]) == pytest.approx((0.0, 52.0, 0.0))
    assert bolt[0][1] == -1.0 and bolt[1][0] == 1.0
    bolt2 = occurrences["Sub-1/Bolt-2"].transform.matrix
    assert (bolt2[0][3], bolt2[1][3], bolt2[2][3]) == pytest.approx((0.0, 54.0, 0.0))
    [root_configuration] = [
        c for c in package.configurations if c.product_id == products["Frame"].id
    ]
    assert root_configuration.body_ids == []  # 根に残る表は無い

    [visualization] = package.visualizations
    assert visualization.statistics["nodes"] == 7  # 根 + 部品 5 + サブアセンブリ 1
    assert visualization.statistics["meshes"] == 3  # Plate, Pin, Bolt(繰り返しは共有)
    resource = next(r for r in package.resources if r.id == visualization.resource_id)
    payload = (output / resource.uri).read_bytes()
    assert validate_glb_bytes(payload).valid
    document = _json_chunk(payload)
    nodes = _node_paths(document)
    assert list(nodes) == [name for name in occurrences if name != "Lid-1"]
    assert "mesh" not in nodes["Sub-1"] and "matrix" not in nodes["Sub-1"]
    assert nodes["Pin-1"]["mesh"] == nodes["Pin-2"]["mesh"]
    assert nodes["Sub-1/Bolt-1"]["mesh"] == nodes["Sub-1/Bolt-2"]["mesh"]
    assert nodes["Pin-2"]["matrix"][12:15] == pytest.approx([100.0, 0.0, 0.0])
    assert nodes["Sub-1/Bolt-2"]["matrix"][12:15] == pytest.approx([0.0, 54.0, 0.0])

    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS" in codes
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in codes
    assert "SLDPRT_ASSEMBLY_PLACEMENT_UNVERIFIED" not in codes
    assert "SLDPRT_DISPLAY_FACE_TESSELLATIONS_DIRECTORY" not in codes
    assert "SLDPRT_DISPLAY_STREAM_UNREADABLE" not in codes
    placed = next(
        d
        for d in result.diagnostics
        if d.code == "SLDASM_PLACEMENT_FROM_COMPONENT_TRANSFORMS"
    )
    assert placed.details["nested"] == 2
    assert placed.details["source"] == "face_tessellations"
    assert result.statistics["occurrences"] == 7
    assert result.statistics["subassemblies"] == 1
    assert result.statistics["hidden_instances"] == 1
    assert result.statistics["nested_placed_instances"] == 2
    assert result.statistics["unplaced_parts"] == 0
    assert "SLDASM_COMPONENTS_SKIPPED" in codes
    assert not codes & {
        "SLDASM_COMPONENTS_WITHOUT_DISPLAY",
        "SLDASM_COMPONENTS_WITHOUT_BODIES",
    }


def test_face_tessellation_renamed_components_are_placed_by_tree_order(
    tmp_path: Path,
) -> None:
    # 表示データの名前(旧)と部品木の名前(新)が食い違う: 順序で照合する
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD, "tree_name": "P-100"},
                {
                    "name": "Pin",
                    "number": 1,
                    "transform": ROTATED,
                    "points": TRIANGLE,
                    "tree_name": "P-200",
                },
            ],
            subassemblies=[
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "tree_name": "S-300",
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "transform": BOLT_OFFSET,
                            "points": QUAD,
                            "tree_name": "P-400",
                        }
                    ],
                }
            ],
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)
    occurrences = _paths(package)
    assert set(occurrences) == {"Plate-1", "Pin-1", "Sub-1", "Sub-1/Bolt-1"}
    assert occurrences["Pin-1"].transform.matrix[0][3] == 10.0
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert (bolt[0][3], bolt[1][3], bolt[2][3]) == pytest.approx((0.0, 52.0, 0.0))
    by_order = next(
        d for d in result.diagnostics if d.code == "SLDASM_PLACEMENT_BY_TREE_ORDER"
    )
    assert by_order.details == {"instances": 3}
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in {d.code for d in result.diagnostics}
    assert result.statistics["unplaced_parts"] == 0

    # 件数が合わなければ順序では置かない(部品木に 1 件多い)
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD, "tree_name": "P-100"},
                {"name": "Pin", "number": 1, "points": None, "tree_only": True},
            ]
        )
    )
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(tmp_path / "out2"),
    )
    codes = {d.code for d in result.diagnostics}
    assert "SLDASM_PLACEMENT_BY_TREE_ORDER" not in codes
    assert "SLDASM_PLACEMENT_UNRESOLVED" in codes
    assert result.statistics["unplaced_parts"] == 1


def test_face_tessellation_nested_part_without_tree_entry_stays_unplaced(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [{"name": "Plate", "number": 1, "points": QUAD}],
            subassemblies=[
                {
                    "name": "Sub",
                    "number": 1,
                    "transform": LIFTED,
                    "children": [
                        {
                            "name": "Bolt",
                            "number": 1,
                            "points": TRIANGLE,
                            "omit_reference": True,
                        }
                    ],
                }
            ],
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)
    assert {o.name for o in package.occurrences} == {"Plate-1"}
    unresolved = next(
        d for d in result.diagnostics if d.code == "SLDASM_PLACEMENT_UNRESOLVED"
    )
    assert unresolved.details == {
        "tables": 1,
        "nested_records": 1,
        "unassigned_tables": 0,
        "source": "face_tessellations",
    }
    document = _json_chunk(
        (
            output / next(r.uri for r in package.resources if r.uri.endswith(".glb"))
        ).read_bytes()
    )
    assert {n["name"] for n in document["nodes"]} == {
        "Frame",
        "Frame (unplaced)",
        "Plate-1",
    }
    assert result.statistics["unplaced_parts"] == 1


def test_tables_without_a_record_stay_at_the_root(tmp_path: Path) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        assembly_document(
            [{"name": "Pin", "number": 1, "transform": ROTATED, "points": TRIANGLE}],
            leading_points=QUAD,
        )
    )
    output = tmp_path / "out"
    result = SldprtImporter().import_file(
        path,
        options=ImportOptions(include_visualization_mesh=True),
        resources=DirectoryResourceWriter(output),
    )
    package = result.package
    validate_package(package, resource_root=output)
    root = package.product_definitions[0]
    [root_configuration] = [
        c for c in package.configurations if c.product_id == root.id
    ]
    assert len(root_configuration.body_ids) == 1
    assert len(package.occurrences) == 1
    unresolved = next(
        d for d in result.diagnostics if d.code == "SLDASM_PLACEMENT_UNRESOLVED"
    )
    assert unresolved.details == {
        "tables": 1,
        "nested_records": 0,
        "unassigned_tables": 1,
        "source": "display_lists",
    }
    document = _json_chunk(
        (
            output / next(r.uri for r in package.resources if r.uri.endswith(".glb"))
        ).read_bytes()
    )
    assert {n["name"] for n in document["nodes"]} == {
        "Frame",
        "Frame (unplaced)",
        "Pin-1",
    }
    assert result.statistics["unplaced_parts"] == 1


# A box with volume, a flat one and their absence (metres, as the tree writes them).
SOLID_BOX = "0 0 0 0.01 0.02 0.03"
FLAT_BOX = "0 0 0 0 0.5 0.2"


def test_component_tree_leaves_say_what_the_tree_knows_about_a_model() -> None:
    xml = (
        '<root><swHeader><swFile id="0" swDocType="ASSEMBLY"/>'
        '<swFile id="1" swDocType="PART"/><swFile id="2" swDocType="PART"/>'
        '<swFile id="3" swDocType="PART"/><swFile id="4" swDocType="ASSEMBLY"/>'
        '</swHeader><swModelList><swModel id="self" swFileRef="0">'
        '<swReference swName="Solid" swReferenceNumber="1" swModelRef="m1"/>'
        '<swReference swName="Sketch" swReferenceNumber="1" swModelRef="m2"/>'
        '<swReference swName="Spare" swReferenceNumber="1" swModelRef="m3"/>'
        '<swReference swName="Empty" swReferenceNumber="1" swModelRef="m4"/>'
        '<swReference swName="Lost" swReferenceNumber="1" swModelRef="gone"/>'
        "</swModel>"
        '<swModel id="m1" swFileRef="1" swLastModifiedStamp="9" '
        f'swBoundingBox="{SOLID_BOX}"/>'
        '<swModel id="m2" swFileRef="2" swLastModifiedStamp="9"/>'
        '<swModel id="m3" swFileRef="3"/>'
        '<swModel id="m4" swFileRef="4" swLastModifiedStamp="9" '
        f'swBoundingBox="{FLAT_BOX}"/>'
        "</swModelList></root>"
    ).encode()
    tree = parse_component_tree(xml)
    leaves = {leaf.name: leaf for leaf in tree.leaves}
    assert list(leaves) == ["Solid", "Sketch", "Spare", "Empty", "Lost"]

    solid = leaves["Solid"]
    assert solid.kind == "part" and solid.loaded
    assert solid.bounds == pytest.approx((0.0, 0.0, 0.0, 10.0, 20.0, 30.0))
    assert solid.has_volume
    assert leaves["Sketch"].loaded and leaves["Sketch"].bounds is None
    assert not leaves["Spare"].loaded
    assert leaves["Empty"].kind == "assembly" and not leaves["Empty"].has_volume
    assert leaves["Lost"].kind is None and not leaves["Lost"].loaded

    # Loaded and without a volume: nothing to display. A component that was
    # not loaded, or one with a real box, is left undecided.
    assert tree.component_bounds
    assert [name for name, leaf in leaves.items() if tree.nothing_to_display(leaf)] == [
        "Sketch",
        "Empty",
    ]

    # A tree that records no box for any component says nothing about them.
    boxless = parse_component_tree(
        xml.replace(f' swBoundingBox="{SOLID_BOX}"'.encode(), b"").replace(
            f' swBoundingBox="{FLAT_BOX}"'.encode(), b""
        )
    )
    assert not boxless.component_bounds
    assert not any(boxless.nothing_to_display(leaf) for leaf in boxless.leaves)


def test_face_tessellation_components_without_tables_stay_in_the_structure(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {
                    "name": "Plate",
                    "number": 1,
                    "points": QUAD,
                    "loaded": True,
                    "bounds": SOLID_BOX,
                },
                # Loaded and without a bounding box: a part without bodies.
                {
                    "name": "Sketch",
                    "number": 1,
                    "transform": SHIFTED,
                    "points": None,
                    "loaded": True,
                },
                # Loaded, with a box that has no volume.
                {
                    "name": "Zone",
                    "number": 1,
                    "points": None,
                    "loaded": True,
                    "bounds": FLAT_BOX,
                },
                # A real box and no tables: its display data is not in the file.
                {
                    "name": "Cover",
                    "number": 1,
                    "points": None,
                    "loaded": True,
                    "bounds": SOLID_BOX,
                },
                # Never loaded: nothing is known about it.
                {"name": "Spare", "number": 1, "points": None},
                {"name": "Lid", "number": 1, "hidden": True, "points": None},
                {"name": "Off", "number": 1, "suppressed": True, "points": None},
            ],
            version=16000,
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    package = result.package
    validate_package(package, resource_root=output)

    # Every component is an occurrence, in the order of the assembly; a
    # suppressed one is only counted.
    assert [o.name for o in package.occurrences] == [
        "Plate-1",
        "Sketch-1",
        "Zone-1",
        "Cover-1",
        "Spare-1",
        "Lid-1",
    ]
    occurrences = {o.name: o for o in package.occurrences}
    configurations = {c.id: c for c in package.configurations}
    assert [
        name
        for name, occurrence in occurrences.items()
        if configurations[occurrence.configuration_id].body_ids
    ] == ["Plate-1"]
    assert occurrences["Sketch-1"].transform.matrix[0][3] == pytest.approx(100.0)
    assert occurrences["Sketch-1"].visible is True
    assert occurrences["Lid-1"].visible is False
    assert occurrences["Sketch-1"].source.source_path == (
        "swXmlContents/COMPINSTANCETREE"
    )
    assert occurrences["Plate-1"].source.source_path == "FaceTessellations/000-000-001"

    # Only the part with tables is drawn.
    document = _json_chunk(_visualization_payload(package, output))
    assert {n["name"] for n in document["nodes"]} == {"Frame", "Plate-1"}

    assert result.statistics["placed_instances"] == 1
    assert result.statistics["components_without_bodies"] == 2
    assert result.statistics["components_without_display"] == 2
    assert result.statistics["hidden_instances"] == 1
    assert result.statistics["suppressed_instances"] == 1
    diagnostics = {item.code: item for item in result.diagnostics}
    without_bodies = diagnostics["SLDASM_COMPONENTS_WITHOUT_BODIES"]
    assert without_bodies.severity == "info"
    assert without_bodies.details == {"count": 2, "source": "face_tessellations"}
    without_display = diagnostics["SLDASM_COMPONENTS_WITHOUT_DISPLAY"]
    assert without_display.severity == "warning"
    assert without_display.details == {
        "count": 2,
        "source": "face_tessellations",
        "all": False,
    }
    assert diagnostics["SLDASM_COMPONENTS_SKIPPED"].details == {
        "hidden": 1,
        "suppressed": 1,
    }


def test_display_list_part_without_bodies_is_not_reported_as_missing(
    tmp_path: Path,
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        display_record_assembly_document(
            [
                {
                    "name": "Plate",
                    "number": 1,
                    "points": QUAD,
                    "loaded": True,
                    "bounds": SOLID_BOX,
                },
                {
                    "name": "Sketch",
                    "number": 1,
                    "transform": SHIFTED,
                    "points": None,
                    "loaded": True,
                },
                {
                    "name": "Ghost",
                    "number": 1,
                    "points": None,
                    "loaded": True,
                    "bounds": SOLID_BOX,
                },
            ]
        )
    )
    output = tmp_path / "out"
    result = _import_assembly(path, output)
    validate_package(result.package, resource_root=output)
    occurrences = {o.name: o for o in result.package.occurrences}
    assert list(occurrences) == ["Plate-1", "Sketch-1", "Ghost-1"]
    assert occurrences["Sketch-1"].transform.matrix[0][3] == pytest.approx(100.0)
    assert result.statistics["components_without_bodies"] == 1
    assert result.statistics["components_without_display"] == 1
    diagnostics = {item.code: item for item in result.diagnostics}
    assert diagnostics["SLDASM_COMPONENTS_WITHOUT_BODIES"].details == {
        "count": 1,
        "source": "display_lists",
    }
    assert diagnostics["SLDASM_COMPONENTS_WITHOUT_DISPLAY"].details["count"] == 1


def test_face_tessellation_tree_without_boxes_leaves_the_reason_open(
    tmp_path: Path,
) -> None:
    # Some releases record a bounding box for the root assembly only. A loaded
    # component without tables may then be a part without bodies or one whose
    # display data is not in the file: it is reported as the latter.
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            [
                {"name": "Plate", "number": 1, "points": QUAD, "loaded": True},
                {"name": "Sketch", "number": 1, "points": None, "loaded": True},
            ],
            version=19000,
        )
    )
    result = _import_assembly(path, tmp_path / "out")
    assert [o.name for o in result.package.occurrences] == ["Plate-1", "Sketch-1"]
    assert result.statistics["components_without_bodies"] == 0
    assert result.statistics["components_without_display"] == 1
    codes = {item.code for item in result.diagnostics}
    assert "SLDASM_COMPONENTS_WITHOUT_DISPLAY" in codes
    assert "SLDASM_COMPONENTS_WITHOUT_BODIES" not in codes


def _import_lenient(path: Path, output: Path):
    """Import without ``strict``: a document without display data still maps."""
    return SldprtImporter().import_file(
        path,
        options=ImportOptions(
            strict=False, include_visualization_mesh=True, include_brep=False
        ),
        resources=DirectoryResourceWriter(output),
    )


def _structure_only_items() -> dict:
    return {
        "instances": [
            {
                "name": "Plate",
                "number": 1,
                "transform": ROTATED,
                "points": QUAD,
                "loaded": True,
                "bounds": SOLID_BOX,
            },
            {"name": "Sketch", "number": 1, "points": None, "loaded": True},
            {"name": "Lid", "number": 1, "hidden": True, "points": TRIANGLE},
            {"name": "Off", "number": 1, "suppressed": True, "points": None},
        ],
        "subassemblies": [
            {
                "name": "Sub",
                "number": 1,
                "transform": LIFTED,
                "children": [
                    {
                        "name": "Bolt",
                        "number": 1,
                        "transform": BOLT_OFFSET,
                        "points": QUAD,
                        "loaded": True,
                        "bounds": SOLID_BOX,
                    },
                    {
                        "name": "Bolt",
                        "number": 2,
                        "transform": BOLT_OFFSET_2,
                        "repeat_of": ("Bolt", 1),
                    },
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    "saved",
    [
        # The environment stream of a 2023+ assembly, no tessellation stream.
        {"version": 16000, "tessellation": False},
        # No display stream of any kind.
        {"tessellation": False, "environment": False},
    ],
)
def test_assembly_saved_without_display_data_keeps_its_structure(
    tmp_path: Path, saved: dict
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(**_structure_only_items(), **saved)
    )
    output = tmp_path / "out"
    result = _import_lenient(path, output)
    package = result.package
    validate_package(package, resource_root=output)

    # Nothing to draw, and the package still says what the assembly holds.
    assert package.visualizations == [] and package.bodies == []
    assert package.metadata["placement_source"] == "component_tree"
    occurrences = _paths(package)
    assert list(occurrences) == [
        "Plate-1",
        "Sketch-1",
        "Lid-1",
        "Sub-1",
        "Sub-1/Bolt-1",
        "Sub-1/Bolt-2",
    ]
    assert occurrences["Plate-1"].transform.matrix == transform_from_tokens(
        ROTATED.split()
    )
    bolt = occurrences["Sub-1/Bolt-1"].transform.matrix
    assert (bolt[0][3], bolt[1][3], bolt[2][3]) == pytest.approx((0.0, 52.0, 0.0))
    assert occurrences["Lid-1"].visible is False
    assert all(
        occurrence.source.source_path == "swXmlContents/COMPINSTANCETREE"
        for name, occurrence in occurrences.items()
        if name != "Sub-1"
    )
    # The two bolts are the same model of the component tree: one product.
    assert (
        occurrences["Sub-1/Bolt-1"].product_id == occurrences["Sub-1/Bolt-2"].product_id
    )
    products = {p.name: p for p in package.product_definitions}
    assert products["Frame"].kind == "assembly"
    assert {"Plate", "Sketch", "Lid", "Bolt"} <= set(products)
    assert all(configuration.body_ids == [] for configuration in package.configurations)

    assert result.statistics["occurrences"] == 6
    assert result.statistics["placed_instances"] == 0
    # Plate and the two bolts; the sketch part has nothing to display anyway.
    assert result.statistics["components_without_display"] == 3
    assert result.statistics["components_without_bodies"] == 1
    assert result.statistics["hidden_instances"] == 1
    assert result.statistics["suppressed_instances"] == 1

    diagnostics = {item.code: item for item in result.diagnostics}
    assert diagnostics["SLDASM_COMPONENTS_WITHOUT_DISPLAY"].details == {
        "count": 3,
        "source": "component_tree",
        "all": True,
    }
    assert diagnostics["SLDASM_COMPONENTS_WITHOUT_BODIES"].details["count"] == 1
    assert diagnostics["SLDPRT_NO_DISPLAY_DATA"].details["reason"] == (
        "display_not_saved"
    )
    # The stream that holds no table by design is not reported as unreadable.
    assert "SLDPRT_DISPLAY_STREAM_UNREADABLE" not in diagnostics
    assert "SLDASM_PLACEMENT_UNRESOLVED" not in diagnostics

    # Strict imports still refuse a document that has nothing to show.
    with pytest.raises(SldprtReadError):
        _import_assembly(path, tmp_path / "strict")


@pytest.mark.parametrize(
    "saved",
    [
        # Before SOLIDWORKS 2023 the tables are in the DisplayLists stream
        # itself: a stream that could not be read may well hold them.
        {"version": 15000},
        # A stream with a face table that could not be decoded is not empty.
        {
            "version": 16000,
            "environment_extra": bytes.fromhex("040000000800000002000000") + bytes(8),
        },
    ],
)
def test_unreadable_display_stream_is_not_taken_for_missing_display_data(
    tmp_path: Path, saved: dict
) -> None:
    path = tmp_path / "Frame.SLDASM"
    path.write_bytes(
        face_tessellation_assembly_document(
            **_structure_only_items(), tessellation=False, **saved
        )
    )
    result = _import_lenient(path, tmp_path / "out")
    assert result.package.occurrences == []
    assert "placement_source" not in result.package.metadata
    codes = {item.code for item in result.diagnostics}
    assert "SLDPRT_DISPLAY_STREAM_UNREADABLE" in codes
    assert "SLDASM_COMPONENTS_WITHOUT_DISPLAY" not in codes
    no_display = next(
        item for item in result.diagnostics if item.code == "SLDPRT_NO_DISPLAY_DATA"
    )
    assert "reason" not in no_display.details
