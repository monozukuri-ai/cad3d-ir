"""The code page of the strings in a STEP file.

Part 21 allows printable ASCII in a string and writes anything else with the
``\\X2\\...\\X0\\`` escapes, which OCCT decodes on its own. Many writers put
the bytes of the machine's code page between the quotes instead: Shift_JIS
from a Japanese system, Windows-1252 from a Western one, GBK from a Chinese
one. OCCT reads such bytes with one code page for the whole process
(``read.step.codepage``, UTF-8 by default), so product names in any other
encoding come out as mojibake.

:func:`detect_codepage` looks at the strings of one file that hold bytes
outside ASCII and names the code page they are written in. It is a guess from
the bytes alone, made only when they are not valid UTF-8 (that is, when the
default would garble them anyway). In this order:

1. Shift_JIS: every string is valid CP932 and holds double-byte characters
   that neither Windows-1252 nor the EUC family writes that way: lead bytes
   ``0x81``-``0x83`` (symbols, full-width letters, hiragana, katakana), or a
   kanji lead byte ``0x88``-``0x9F`` followed by a byte outside ASCII. A
   single-byte half-width katakana standing alone counts against it (that is
   what an accented capital of Windows-1252 looks like).
2. Shift_JIS written in half-width katakana only: runs of three or more such
   bytes, or a voiced sound mark after a letter that takes one. Runs between
   two ASCII letters do not count (accented letters inside a Western word).
   Runs of even length that also read as common GB 2312 characters and hold no
   sound mark are left to the next rule.
3. The EUC family, pairs of bytes: EUC-JP when the pairs include the kana rows
   and nothing else speaks against it, GBK when at least two pairs are common
   Chinese characters outside ASCII words.
4. Anything else is Windows-1252, or ISO 8859-1 when a byte is undefined
   there.

Korean, Big5 and the other code pages are not recognised; their strings come
out wrong, as they did under the UTF-8 default.

The strings are not converted by OCCT: its Shift_JIS conversion drops a name
that holds a vendor extension of CP932 and passes half-width katakana through,
and its GB conversion misreads the characters GBK adds to GB 2312. The file is
read with :data:`RAW_CODEPAGE`, which keeps every byte as the character of the
same value, and :func:`decode_raw` turns such a string into the text the file
holds with Python's codec for the detected code page.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

#: Detected code page → the Python codec that reads it.
CODECS: dict[str, str] = {
    "SJIS": "cp932",
    "EUC": "euc_jp",
    "GB": "gbk",
    "CP1252": "cp1252",
    "iso8859-1": "latin-1",
}
#: Code pages this module can return.
CODEPAGES = tuple(CODECS)
#: OCCT ``read.step.codepage`` value under which a byte ``b`` of a string
#: arrives as the character ``chr(b)``.
RAW_CODEPAGE = "iso8859-1"

_HIGH_RUN = re.compile(rb"[\x80-\xff]+")
_RAW_SEGMENT = re.compile(r"[\x00-\xff]+|[^\x00-\xff]+")
_CHUNK_BYTES = 8 * 1024 * 1024
# Bytes searched on each side of a run for the quotes of its string.
_CONTEXT_BYTES = 512
# Strings examined per file. Names repeat; a few thousand settle the guess.
_MAX_SAMPLES = 4000
# Bytes that end a line or a statement. Neither is the second byte of a
# character in the code pages above, so a file can be cut after one.
_SAFE_CUTS = (b"\n", b";")
_KANA_ROWS = frozenset({0xA4, 0xA5})
# Half-width katakana that take the voiced sound mark (0xDE): ｳ, ｶ-ﾄ, ﾊ-ﾎ;
# the last five also take the semi-voiced one (0xDF).
_VOICED = frozenset({0xB3, *range(0xB6, 0xC5), *range(0xCA, 0xCF)})
_SEMI_VOICED = frozenset(range(0xCA, 0xCF))


def _safe_cut(data: bytes) -> int:
    """Where ``data`` can be cut without splitting a character (0: nowhere)."""
    for mark in _SAFE_CUTS:
        at = data.rfind(mark)
        if at >= 0:
            return at + 1
    return 0


def string_samples(path: Path, *, limit: int = _MAX_SAMPLES) -> list[bytes]:
    """The quoted strings of a file that hold bytes outside ASCII.

    Each sample is what stands between the quotes around such a run of bytes.
    When no quotes are near it is the run itself, with the ASCII byte after
    it when that can be the second byte of the run's last character. The file
    is read in pieces that end after a line break or a statement, so no
    character is cut in two; pure ASCII files, the usual case, are recognised
    a piece at a time without scanning for strings.
    """
    samples: dict[bytes, None] = {}
    with Path(path).open("rb") as stream:
        carry = b""
        while len(samples) < limit:
            chunk = stream.read(_CHUNK_BYTES)
            data = carry + chunk
            if not data:
                break
            # The unfinished line waits for the next piece.
            cut = _safe_cut(data) if chunk else len(data)
            carry = data[cut:]
            piece = data[:cut]
            if not piece.isascii():
                for match in _HIGH_RUN.finditer(piece):
                    first, last = match.span()
                    start = piece.rfind(b"'", max(0, first - _CONTEXT_BYTES), first)
                    end = piece.find(b"'", last, last + _CONTEXT_BYTES)
                    if start >= 0 and end >= 0 and b"\n" not in piece[start:end]:
                        samples.setdefault(piece[start + 1 : end])
                    elif last < len(piece) and 0x40 <= piece[last] <= 0x7E:
                        samples.setdefault(piece[first : last + 1])
                    else:
                        samples.setdefault(match.group())
                    if len(samples) >= limit:
                        break
            if not chunk:
                break
    return list(samples)


def _decodes(samples: list[bytes], codec: str) -> bool:
    try:
        for sample in samples:
            sample.decode(codec)
    except UnicodeDecodeError:
        return False
    return True


def _is_letter(byte: int) -> bool:
    return 0x41 <= byte <= 0x5A or 0x61 <= byte <= 0x7A


@dataclass(slots=True)
class _Run:
    """One run of bytes outside ASCII inside a sample."""

    data: bytes
    start: int
    # Between two ASCII letters: accented letters inside a Western word.
    embedded: bool


def _runs(sample: bytes) -> list[_Run]:
    runs = []
    for match in _HIGH_RUN.finditer(sample):
        first, last = match.span()
        embedded = (
            first > 0
            and last < len(sample)
            and _is_letter(sample[first - 1])
            and _is_letter(sample[last])
        )
        runs.append(_Run(match.group(), first, embedded))
    return runs


def _has_voiced_kana(runs: list[bytes]) -> bool:
    """Whether a run holds a sound mark right after a katakana that takes it."""
    for run in runs:
        for index in range(1, len(run)):
            if (run[index] == 0xDE and run[index - 1] in _VOICED) or (
                run[index] == 0xDF and run[index - 1] in _SEMI_VOICED
            ):
                return True
    return False


@dataclass(slots=True)
class _ShiftJis:
    """What the samples hold when read as Shift_JIS."""

    kana_pairs: int = 0
    kanji_pairs: int = 0
    other_pairs: int = 0
    lone_halfwidth: int = 0

    @property
    def pairs(self) -> int:
        return self.kana_pairs + self.kanji_pairs + self.other_pairs


def _shift_jis(samples: list[bytes]) -> _ShiftJis | None:
    """Count the characters of the samples as Shift_JIS, ``None`` when invalid."""
    if not _decodes(samples, "cp932"):
        return None
    found = _ShiftJis()
    for sample in samples:
        index, size = 0, len(sample)
        while index < size:
            byte = sample[index]
            if byte < 0x80:
                index += 1
            elif 0xA1 <= byte <= 0xDF:
                before = index > 0 and sample[index - 1] >= 0x80
                after = index + 1 < size and sample[index + 1] >= 0x80
                if not before and not after:
                    found.lone_halfwidth += 1
                index += 1
            else:
                trail = sample[index + 1] if index + 1 < size else 0
                if byte in (0x81, 0x82, 0x83):
                    found.kana_pairs += 1
                elif 0x88 <= byte <= 0x9F and trail >= 0x80:
                    found.kanji_pairs += 1
                else:
                    found.other_pairs += 1
                index += 2
    return found


@dataclass(slots=True)
class _Pairs:
    """What the samples hold when read as lead and trail bytes (EUC, GBK)."""

    kana: int = 0
    common: int = 0
    embedded: int = 0
    extension: int = 0
    other: int = 0


def _pairs(samples: list[bytes]) -> _Pairs | None:
    """Count the samples as two-byte characters, ``None`` when they are not."""
    found = _Pairs()
    for sample in samples:
        inside = {
            offset
            for run in _runs(sample)
            if run.embedded
            for offset in range(run.start, run.start + len(run.data))
        }
        index, size = 0, len(sample)
        while index < size:
            lead = sample[index]
            if lead < 0x80:
                index += 1
                continue
            if lead in (0x80, 0xFF) or index + 1 >= size:
                return None
            trail = sample[index + 1]
            if trail < 0x40 or trail in (0x7F, 0xFF):
                return None
            if lead < 0xA1 or trail < 0xA1:
                found.extension += 1
            elif index in inside:
                found.embedded += 1
            elif lead in _KANA_ROWS:
                found.kana += 1
            elif 0xB0 <= lead <= 0xD7:
                found.common += 1
            else:
                found.other += 1
            index += 2
    return found


def guess_codepage(samples: list[bytes]) -> str | None:
    """The code page of strings with these bytes, ``None`` for UTF-8."""
    if not samples or _decodes(samples, "utf-8"):
        return None
    shift_jis = _shift_jis(samples)
    pairs = _pairs(samples)
    if shift_jis is not None:
        evidence = 2 * shift_jis.kana_pairs + shift_jis.kanji_pairs
        if evidence > shift_jis.lone_halfwidth:
            return "SJIS"
        if shift_jis.pairs == 0:
            # Half-width katakana only: words of it, not accented letters.
            free = [
                run.data
                for sample in samples
                for run in _runs(sample)
                if not run.embedded
            ]
            voiced = _has_voiced_kana(free)
            as_chinese = (
                pairs is not None
                and pairs.common >= 2
                and all(len(run) % 2 == 0 for run in free)
            )
            if voiced or (any(len(run) >= 3 for run in free) and not as_chinese):
                return "SJIS"
    if pairs is not None:
        if (
            pairs.kana >= 2
            and not pairs.extension
            and not pairs.embedded
            and _decodes(samples, "euc_jp")
        ):
            return "EUC"
        if (
            pairs.common >= 2
            and pairs.common >= 2 * (pairs.extension + pairs.embedded)
            and _decodes(samples, "gbk")
        ):
            return "GB"
    return "CP1252" if _decodes(samples, "cp1252") else "iso8859-1"


def detect_codepage(path: Path) -> str | None:
    """The code page a STEP file's strings are written in (``None``: UTF-8)."""
    return guess_codepage(string_samples(path))


def decode_raw(text: str, codepage: str) -> str:
    """The text of a string that was read with :data:`RAW_CODEPAGE`.

    Every character up to ``U+00FF`` stands for the byte of the same value;
    such stretches are decoded with the codec of ``codepage``. Characters
    beyond (from ``\\X2\\`` escapes) are kept. Bytes the codec cannot read
    become ``U+FFFD``.
    """
    codec = CODECS[codepage]
    if codec == "latin-1" or text.isascii():
        return text
    parts = []
    for segment in _RAW_SEGMENT.findall(text):
        if segment.isascii() or ord(segment[0]) > 0xFF:
            parts.append(segment)
        else:
            parts.append(segment.encode("latin-1").decode(codec, errors="replace"))
    return "".join(parts)


__all__ = [
    "CODECS",
    "CODEPAGES",
    "RAW_CODEPAGE",
    "decode_raw",
    "detect_codepage",
    "guess_codepage",
    "string_samples",
]
