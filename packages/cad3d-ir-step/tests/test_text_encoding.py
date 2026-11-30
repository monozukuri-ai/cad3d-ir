"""Strings written in a code page instead of the Part 21 escapes."""

from __future__ import annotations

from pathlib import Path

import pytest
from cad3d_ir import DirectoryResourceWriter
from cad3d_ir.importers import ImportOptions
from OCP.Interface import Interface_Static
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from synthetic import nested_document, write_step

from cad3d_ir_step import StepImporter
from cad3d_ir_step import encoding as encoding_module
from cad3d_ir_step import importer as importer_module
from cad3d_ir_step import xde as xde_module
from cad3d_ir_step.encoding import (
    decode_raw,
    detect_codepage,
    guess_codepage,
    string_samples,
)
from cad3d_ir_step.export import export_step


def _step_with_names(folder: Path, frame: bytes, bolt: bytes) -> Path:
    """The nested test assembly with the bytes of two product names replaced."""
    source = folder / "ascii.step"
    write_step(nested_document(), source)
    text = source.read_bytes()
    assert b"'Frame'" in text and b"'Bolt'" in text
    path = folder / "named.step"
    path.write_bytes(
        text.replace(b"'Frame'", b"'" + frame + b"'").replace(
            b"'Bolt'", b"'" + bolt + b"'"
        )
    )
    return path


def _product_names(path: Path, out: Path):
    result = StepImporter(body_mesh_resources=False).import_file(
        path,
        options=ImportOptions(include_visualization_mesh=False, include_brep=False),
        resources=DirectoryResourceWriter(out),
    )
    return result, {product.name for product in result.package.product_definitions}


@pytest.mark.parametrize(
    ("codec", "frame", "bolt", "codepage"),
    [
        # Kana and kanji of Shift_JIS, with half-width katakana in one name.
        ("cp932", "ブラケット", "六角ﾎﾞﾙﾄ M6", "SJIS"),
        # Second bytes in the ASCII range, a backslash among them.
        ("cp932", "表示ソケット", "能力予定表 十", "SJIS"),
        # Vendor extensions of CP932 (circled digits, (株), IBM kanji).
        ("cp932", "①㈱髙ﾎﾞﾙﾄ", "Ⅱ型 ブラケット", "SJIS"),
        # Half-width katakana alone.
        ("cp932", "ﾌﾞﾗｹｯﾄ", "ﾎﾞﾙﾄ M6", "SJIS"),
        # Accented letters of a Western code page, with its punctuation.
        ("cp1252", "Ø12 x CONEXÃO RETA", "Parafuso “cabeça” – M6 €", "CP1252"),
        ("gbk", "支架", "螺栓 M6", "GB"),
        # A character GBK has and GB 2312 does not.
        ("gbk", "支架镕", "螺栓 M6", "GB"),
        ("euc_jp", "ブラケット", "六角ボルト", "EUC"),
    ],
)
def test_names_in_a_code_page_are_read_with_it(
    tmp_path: Path, codec: str, frame: str, bolt: str, codepage: str
) -> None:
    path = _step_with_names(tmp_path, frame.encode(codec), bolt.encode(codec))
    assert detect_codepage(path) == codepage
    before = Interface_Static.CVal_s("read.step.codepage")

    result, names = _product_names(path, tmp_path / "out")

    assert {frame, bolt} <= names
    # The setting is process-wide: it is back to what it was.
    assert Interface_Static.CVal_s("read.step.codepage") == before
    diagnostic = next(
        item for item in result.diagnostics if item.code == "STEP_TEXT_CODEPAGE_ASSUMED"
    )
    assert (diagnostic.severity, diagnostic.action) == ("info", "normalized")
    assert diagnostic.details == {"codepage": codepage}
    assert result.statistics["text_codepage"] == codepage


def test_ascii_and_utf8_files_keep_the_default(tmp_path: Path) -> None:
    path = _step_with_names(tmp_path, "ブラケット".encode(), "六角ボルト M6".encode())
    assert detect_codepage(path) is None
    result, names = _product_names(path, tmp_path / "out")
    assert {"ブラケット", "六角ボルト M6"} <= names
    assert result.statistics["text_codepage"] is None
    assert "STEP_TEXT_CODEPAGE_ASSUMED" not in {
        item.code for item in result.diagnostics
    }

    plain = tmp_path / "ascii.step"
    assert string_samples(plain) == []
    assert detect_codepage(plain) is None


def test_external_file_names_in_a_code_page_are_read_with_it(tmp_path: Path) -> None:
    # An AP214 assembly that keeps its parts in other files, with the file
    # names written in Shift_JIS.
    source = tmp_path / "main.step"
    write_step(nested_document(), source, schema="AP214CD", part_prefix="part_")
    text = source.read_bytes()
    assert b"part_Frame.stp" in text and b"part_Bolt.stp" in text
    source.write_bytes(
        text.replace(b"part_Frame.stp", "部品_フレーム.stp".encode("cp932")).replace(
            b"part_Bolt.stp", "ﾎﾞﾙﾄ 表.stp".encode("cp932")
        )
    )

    result = StepImporter(body_mesh_resources=False).import_file(
        source,
        options=ImportOptions(include_visualization_mesh=False, include_brep=False),
        resources=DirectoryResourceWriter(tmp_path / "out"),
    )

    names = [item.name for item in result.package.source_documents[0].dependencies]
    assert {"部品_フレーム.stp", "ﾎﾞﾙﾄ 表.stp"} <= set(names)
    diagnostic = next(
        item
        for item in result.diagnostics
        if item.code == "STEP_EXTERNAL_REFERENCES_NOT_READ"
    )
    assert {"部品_フレーム.stp", "ﾎﾞﾙﾄ 表.stp"} <= set(diagnostic.details["references"])
    assert result.statistics["text_codepage"] == "SJIS"


def test_a_step_written_from_such_a_file_has_the_names(tmp_path: Path) -> None:
    # The names are decoded in the document itself, so the STEP written from
    # it carries them in the Part 21 form and reads back under the default.
    path = _step_with_names(
        tmp_path, "ブラケット".encode("cp932"), "六角ﾎﾞﾙﾄ M6".encode("cp932")
    )
    written = tmp_path / "written.step"
    export_step(path, written)

    assert detect_codepage(written) is None
    _result, names = _product_names(written, tmp_path / "out")
    assert {"ブラケット", "六角ﾎﾞﾙﾄ M6"} <= names


def test_labels_without_a_name_are_passed_over(tmp_path: Path) -> None:
    # Most labels of a document carry no name (the faces a colour is put on,
    # for one). The names are rewritten without touching those.
    document = nested_document()
    main = document.Main()
    bare = main.FindChild(900, True)
    assert not bare.IsAttribute(TDataStd_Name.GetID_s())
    TDataStd_Name.Set_s(
        main.FindChild(901, True),
        TCollection_ExtendedString("ボルト".encode("cp932").decode("latin-1"), True),
    )

    importer_module._decode_names(document, "SJIS")

    attribute = TDataStd_Name()
    assert main.FindChild(901, False).FindAttribute(TDataStd_Name.GetID_s(), attribute)
    assert attribute.Get().ToExtString() == "ボルト"
    assert xde_module._label_name(bare) is None


def _guess(codec: str, *texts: str) -> str | None:
    return guess_codepage([text.encode(codec) for text in texts])


def test_japanese_text_is_shift_jis() -> None:
    assert _guess("cp932", "ボルト") == "SJIS"
    # Katakana whose second bytes are all ASCII letters.
    assert _guess("cp932", "ナット") == "SJIS"
    # Kanji alone, with a second byte outside ASCII.
    assert _guess("cp932", "軸受") == "SJIS"
    assert _guess("cp932", "本体", "上蓋") == "SJIS"
    # Half-width katakana: a sound mark, or a word of three letters or more.
    assert _guess("cp932", "ﾎﾞﾙﾄ") == "SJIS"
    assert _guess("cp932", "ﾅｯﾄ") == "SJIS"
    assert _guess("cp932", "ｼｬﾌﾄ", "ﾋﾟﾝ") == "SJIS"
    # Runs of even length without a sound mark read as GB 2312 too, and are
    # taken for it.
    assert _guess("cp932", "ｼｬﾌﾄ") == "GB"


def test_western_text_is_not_taken_for_an_asian_code_page() -> None:
    assert _guess("cp1252", "CONEXÃO", "Ø12") == "CP1252"
    # Punctuation of Windows-1252 next to letters and accented letters.
    assert _guess("cp1252", "M6 – 30") == "CP1252"
    assert _guess("cp1252", "O’Ring", "Driver’s seat") == "CP1252"
    assert _guess("cp1252", "Ø10–Ø12") == "CP1252"
    assert _guess("cp1252", "Œuvre", "Škoda") == "CP1252"
    # Two accented letters side by side inside a word.
    assert _guess("cp1252", "Größe", "créée") == "CP1252"
    assert _guess("cp1252", "SEÇÃO A", "FIXAÇÃO", "VEDAÇÃO", "CONEXÃO") == "CP1252"
    assert _guess("cp1252", "CRÉÉE") == "CP1252"
    assert _guess("cp1252", "Straße", "MAßE", "AÑO") == "CP1252"
    # A byte Windows-1252 leaves undefined.
    assert guess_codepage([b"A\x81 "]) == "iso8859-1"


def test_chinese_and_euc_japanese_text() -> None:
    assert _guess("gbk", "螺栓") == "GB"
    assert _guess("gbk", "支架A", "螺栓 M6", "创建") == "GB"
    assert _guess("gbk", "支架镕") == "GB"
    assert _guess("euc_jp", "ボルト") == "EUC"
    assert _guess("euc_jp", "六角ボルト", "ブラケット") == "EUC"
    assert guess_codepage([]) is None
    assert guess_codepage(["π ≈ 3.14".encode()]) is None


def test_samples_are_the_strings_around_the_bytes(tmp_path: Path) -> None:
    path = tmp_path / "strings.step"
    name = "六角ﾎﾞﾙﾄ".encode("cp932")
    path.write_bytes(
        b"#1=PRODUCT('" + name + b"','" + name + b"','',(#2));\n"
        b"#3=PRODUCT('plain','plain','',(#2));\n"
    )
    assert string_samples(path) == [name]


@pytest.mark.parametrize("codec", ["cp932", "utf-8", "gbk"])
def test_strings_are_never_cut_at_the_end_of_a_piece(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, codec: str
) -> None:
    # The file is read in pieces. Whatever the size of a piece, a string is
    # sampled whole: a character cut in two would not decode.
    names = ["ブラケット", "六角ボルト", "軸受", "本体カバー"]
    if codec == "gbk":
        names = ["支架", "螺栓", "创建", "轴承座"]
    lines = [
        f"#{index}=PRODUCT('{name}','{name}','',(#2));\n".encode(codec)
        for index, name in enumerate(names * 5, start=1)
    ]
    path = tmp_path / "pieces.step"
    path.write_bytes(b"".join(lines))
    expected = {name.encode(codec) for name in names}
    for size in (7, 16, 33, 64, 257):
        monkeypatch.setattr(encoding_module, "_CHUNK_BYTES", size)
        assert set(string_samples(path)) == expected
    # One statement after another without a line break.
    path.write_bytes(b"".join(line.rstrip(b"\n") for line in lines))
    monkeypatch.setattr(encoding_module, "_CHUNK_BYTES", 16)
    assert set(string_samples(path)) == expected


def test_a_string_without_quotes_nearby_is_still_whole_characters(
    tmp_path: Path,
) -> None:
    # A statement cut inside a string (a semicolon in it), and a string longer
    # than the search for its quotes: the samples are parts of the strings,
    # and each part still decodes.
    long_name = ("ナット " * 200).strip()
    path = tmp_path / "long.step"
    path.write_bytes(
        f"#1=PRODUCT('ボルト;ナット','x','',(#2));\n#2=PRODUCT('{long_name}','y','',(#2));\n".encode(
            "cp932"
        )
    )
    samples = string_samples(path)
    assert samples
    for sample in samples:
        sample.decode("cp932")
    assert detect_codepage(path) == "SJIS"


def test_raw_strings_are_decoded_with_the_codec() -> None:
    def raw(text: str, codec: str) -> str:
        return text.encode(codec).decode("latin-1")

    assert decode_raw(raw("六角ﾎﾞﾙﾄ M6", "cp932"), "SJIS") == "六角ﾎﾞﾙﾄ M6"
    assert decode_raw(raw("表示ソケット", "cp932"), "SJIS") == "表示ソケット"
    assert decode_raw(raw("支架镕", "gbk"), "GB") == "支架镕"
    assert decode_raw(raw("Ø12 “q” €", "cp1252"), "CP1252") == "Ø12 “q” €"
    assert decode_raw("plain", "SJIS") == "plain"
    assert decode_raw("café", "iso8859-1") == "café"
    # Characters from an escape are kept beside the raw bytes.
    assert decode_raw("ボ" + raw("ルト", "cp932"), "SJIS") == "ボルト"
    # A byte the codec cannot read does not lose the rest.
    assert decode_raw(raw("ボルト", "cp932") + "\u0083", "SJIS") == "ボルト�"
