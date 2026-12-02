"""CV-fix A: the readings of a file's bytes that the forbidden-source scan tries.

decode_texts returns every (encoding, text) pair worth scanning, likeliest first. A byte
string that is no UTF-8 gets every wide reading, and Latin-1 only when it holds no NUL or
is nearly all plain ASCII; a UTF-8 string always keeps its UTF-8 reading first.
"""

from __future__ import annotations

import codecs

import pytest

from grithstow.gates.decoding import decode_texts

WIDE = ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]


def names(data: bytes) -> list[str]:
    return [name for name, _text in decode_texts(data)]


def test_empty_data_is_one_empty_utf8_reading() -> None:
    assert decode_texts(b"") == [("utf-8", "")]


def test_plain_text_is_read_as_utf8_only() -> None:
    assert decode_texts(b"import os\n") == [("utf-8", "import os\n")]


def test_a_utf8_byte_order_mark_is_dropped_from_the_text() -> None:
    assert decode_texts(codecs.BOM_UTF8 + b"hi") == [("utf-8", "hi")]


def test_utf8_text_with_a_nul_byte_is_also_read_in_every_wide_encoding() -> None:
    readings = decode_texts(b"abc\0")

    assert [name for name, _text in readings] == ["utf-8", *WIDE]
    assert readings[0][1] == "abc\0"


def test_a_byte_that_is_no_utf8_adds_wide_readings_and_latin_1() -> None:
    readings = decode_texts(b"caf\xe9")

    assert [name for name, _text in readings] == [*WIDE, "latin-1"]
    assert dict(readings)["latin-1"] == "caf\xe9"


def test_a_utf16_text_with_a_mark_is_read_without_the_mark() -> None:
    data = codecs.BOM_UTF16_LE + "hi there".encode("utf-16-le")

    readings = dict(decode_texts(data))

    assert readings["utf-16-le"] == "hi there"
    assert "utf-8" not in readings


def test_a_utf16_big_endian_text_with_a_mark_is_read_without_the_mark() -> None:
    data = codecs.BOM_UTF16_BE + "hi there".encode("utf-16-be")

    assert dict(decode_texts(data))["utf-16-be"] == "hi there"


def test_a_utf32_text_with_a_mark_is_read_without_the_mark() -> None:
    data = codecs.BOM_UTF32_LE + "word".encode("utf-32-le")

    assert dict(decode_texts(data))["utf-32-le"] == "word"


def test_a_stray_byte_planted_in_ascii_text_still_gets_a_latin_1_reading() -> None:
    data = b"plain text " * 20 + b"\0\xff"

    readings = dict(decode_texts(data))

    assert "latin-1" in readings
    assert readings["latin-1"].startswith("plain text ")


def test_binary_data_with_a_nul_byte_gets_no_latin_1_reading() -> None:
    data = bytes(range(0x80, 0x100)) + b"\0" * 8

    assert names(data) == WIDE


@pytest.mark.parametrize("filler", [b"\x01", b"\x7f", b"\x80"])
def test_data_that_is_mostly_control_bytes_is_not_read_as_latin_1(
    filler: bytes,
) -> None:
    data = filler * 30 + b"\0\xff"

    assert "latin-1" not in names(data)


def test_text_with_a_few_odd_bytes_counts_as_plain() -> None:
    data = b"a" * 95 + b"\0" * 4 + b"\xff"

    assert "latin-1" in names(data)


def test_data_with_a_fifth_of_odd_bytes_is_binary() -> None:
    data = b"a" * 80 + b"\0" * 19 + b"\xff"

    assert "latin-1" not in names(data)
