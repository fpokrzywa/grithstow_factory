"""The word-matching rule of docs/contracts/forbidden-source-scan.md.

Terms are data (config/denylist.yaml); nothing in this module spells one.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable, Sequence

_INVISIBLE = dict.fromkeys(map(ord, "​‌‍⁠﻿­"))
_WORD = re.compile(r"[^\W_]+")
_DIGITS = frozenset("0123456789")


def normalize(text: str) -> str:
    """NFKC, then drop zero-width characters and soft hyphens."""
    stripped = text.translate(_INVISIBLE)
    return unicodedata.normalize("NFKC", stripped).translate(_INVISIBLE)


def split_case(word: str) -> list[str]:
    """Split at `xY` and `XYz`; never between letters and digits."""
    pieces: list[str] = []
    start = 0
    for index in range(1, len(word)):
        previous, current = word[index - 1], word[index]
        boundary = previous.islower() and current.isupper()
        if (
            not boundary
            and previous.isupper()
            and current.isupper()
            and index + 1 < len(word)
            and word[index + 1].islower()
        ):
            boundary = True
        if boundary:
            pieces.append(word[start:index])
            start = index
    pieces.append(word[start:])
    return pieces


def word_sequences(text: str) -> tuple[list[str], list[str]]:
    """The words as they are, and the words also split at case changes (casefolded)."""
    words = _WORD.findall(normalize(text))
    plain = [word.casefold() for word in words]
    split = [piece.casefold() for word in words for piece in split_case(word)]
    return plain, split


def term_parts(term: str) -> tuple[str, ...]:
    return tuple(word.casefold() for word in _WORD.findall(normalize(term)))


def _hash_word(word: str) -> str:
    return hashlib.sha256(word.encode("utf-8")).hexdigest()


def term_digest(term: str) -> str:
    """Hash the normalized, casefolded word in a one-word term."""
    parts = term_parts(term)
    if len(parts) != 1:
        raise ValueError("A digest term must contain exactly one word")
    return _hash_word(parts[0])


def _word_digests(word: str) -> Iterable[str]:
    yield _hash_word(word)
    for size in (1, 2):
        if len(word) > size and all(char in _DIGITS for char in word[-size:]):
            yield _hash_word(word[:-size])


def _word_matches(word: str, part: str) -> bool:
    if word == part:
        return True
    if not word.startswith(part):
        return False
    tail = word[len(part) :]
    return 1 <= len(tail) <= 2 and all(char in _DIGITS for char in tail)


def _sequence_matches(sequence: Sequence[str], parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    joined = "".join(parts)
    count = len(parts)
    for index, word in enumerate(sequence):
        if count == 1:
            if _word_matches(word, parts[0]):
                return True
            continue
        if _word_matches(word, joined):
            return True
        end = index + count
        if end > len(sequence):
            continue
        if all(sequence[index + k] == parts[k] for k in range(count - 1)) and (
            _word_matches(sequence[end - 1], parts[-1])
        ):
            return True
    return False


def matching_terms(
    text: str, terms: Iterable[tuple[str, ...]], *, digests: tuple[str, ...] = ()
) -> list[int]:
    """Zero-based indexes of the terms that `text` matches."""
    plain, split = word_sequences(text)
    if not plain:
        return []
    plain_terms = tuple(terms)
    matches = [
        index
        for index, parts in enumerate(plain_terms)
        if _sequence_matches(plain, parts) or _sequence_matches(split, parts)
    ]
    if digests:
        candidates = {
            digest for word in set(plain + split) for digest in _word_digests(word)
        }
        matches.extend(
            index
            for index, digest in enumerate(digests, start=len(plain_terms))
            if digest in candidates
        )
    return matches
