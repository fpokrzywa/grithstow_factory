"""Bytes to text for the forbidden-source scan: decode first, then decide "binary".

A file is scanned under every encoding it could be read in, so a missing or lying byte
order mark, or a stray NUL, hides nothing.
"""

from __future__ import annotations

import codecs

_WIDE = ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be")
_WIDE_MARKS = (
    codecs.BOM_UTF32_LE,
    codecs.BOM_UTF32_BE,
    codecs.BOM_UTF16_LE,
    codecs.BOM_UTF16_BE,
)
_PLAIN = bytes(range(0x20, 0x7F)) + b"\t\n\r\f"
# Data that is no text encoding and holds NUL bytes counts as binary, unless nearly all
# of it is plain ASCII (text with a stray byte planted in it).
_MOSTLY_PLAIN = 0.9


def _mostly_plain(data: bytes) -> bool:
    other = len(data.translate(None, _PLAIN))
    return other <= (1 - _MOSTLY_PLAIN) * len(data)


def decode_texts(data: bytes) -> list[tuple[str, str]]:
    """Every (encoding, text) reading worth scanning, likeliest first; [] means binary.

    UTF-8 (with or without a mark) always counts. UTF-16 and UTF-32, both byte orders,
    are tried when the data has a mark, a NUL byte or is not UTF-8: ASCII inside real
    binary data never forms a word in them, so they need no "looks like text" test.
    Latin-1 is the reading of other bytes without NULs.
    """
    texts: list[tuple[str, str]] = []
    try:
        texts.append(("utf-8", data.decode("utf-8-sig")))
        is_utf8 = True
    except UnicodeDecodeError:
        is_utf8 = False
    marked = data.startswith(_WIDE_MARKS)
    has_nul = b"\0" in data
    if marked or has_nul or not is_utf8:
        for name in _WIDE:
            text = data.decode(name, errors="replace")
            texts.append((name, text.removeprefix("\ufeff")))
    if not is_utf8 and (not has_nul or _mostly_plain(data)):
        texts.append(("latin-1", data.decode("latin-1")))
    return texts
