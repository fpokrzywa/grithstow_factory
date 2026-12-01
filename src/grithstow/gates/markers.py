"""Environment markers (PEP 508), answered True, False or None for "cannot tell".

packaging reads the markers and judges each comparison. Only a certain False takes a
package out of the license check, so a marker packaging does not parse, a variable whose
value is not known (an `extra`) and a comparison that uv may read in another way are
None, and the caller treats None as "may be active".
"""

from __future__ import annotations

import os
import platform
import re
import sys
import warnings

from packaging.markers import Marker
from packaging.specifiers import Specifier
from packaging.version import Version

# One comparison of a marker that packaging has parsed, and what is left around them.
_COMPARISON = re.compile(
    r"""(?P<left>[a-z_.]+|'[^']*'|"[^"]*")[ \t]*
    (?P<operator>===|[=!<>~]=|[<>]|not[ \t]+in|in)[ \t]*
    (?P<right>[a-z_.]+|'[^']*'|"[^"]*")""",
    re.VERBOSE,
)
_AROUND = re.compile(r"(?:[() \t]|and|or)*")
# A plain release (uv reads no number of any length), and what may follow one in a
# version that is written as PEP 440 normalizes it, without an epoch.
_RELEASE = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9})*")
_SUFFIX = re.compile(
    r"(?:(?:a|b|rc)[0-9]{1,9})?(?:\.post[0-9]{1,9})?(?:\.dev[0-9]{1,9})?"
    r"(?:\+[a-z0-9]{1,9}(?:\.[a-z0-9]{1,9})*)?"
)
_VERSION_NAMES = frozenset({"python_version", "python_full_version"})
_ALIASES = {"python_implementation": "platform_python_implementation"}
# Comparisons with a known answer, for an environment whose extra is "t". The blanks keep
# what stands next to one a token of its own.
_KNOWN = {True: " extra == 't' ", False: " extra == 'f' "}


def marker_environment() -> dict[str, str]:
    """The markers of the running interpreter that this module understands."""
    return {
        "os_name": os.name,
        "sys_platform": sys.platform,
        "platform_system": platform.system(),
        "platform_machine": platform.machine(),
        "platform_python_implementation": platform.python_implementation(),
        "implementation_name": sys.implementation.name,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}",
        "python_full_version": platform.python_version(),
    }


def _readings(text: str) -> set[str]:
    """A version as it is written and its release alone, which is all uv may read."""
    release = _RELEASE.match(text)
    if release is None or not _SUFFIX.fullmatch(text, release.end()):
        raise ValueError
    return {text, release[0]}


def _judge_version(
    value: str, operator: str, literal: str, *, literal_first: bool
) -> bool | None:
    """A comparison with a Python version; None unless every reading gives one answer.

    ValueError for a version, or a clause, that the readings do not know.
    """
    if operator in ("in", "not in"):
        items = [item for item in literal.split(" ") if item]
        if literal_first or not all(map(_RELEASE.fullmatch, [value, *items])):
            return None
        # A part of the text, an item of the list, or the same release as an item.
        same = Version(value) in map(Version, items)
        if not (value in literal) == (value in items) == same:
            return None
        return same == (operator == "in")
    if operator == "===" or (literal_first and operator == "~="):
        return None
    Specifier(f"{operator}{literal}")  # uv puts the literal last, wherever it stands
    # packaging and uv read the 3.12.1+ of an untagged build like this.
    values = _readings(f"{value}local" if value.endswith("+") else value)
    prefix = literal.removesuffix(".*") if operator in ("==", "!=") else literal
    wildcard = prefix != literal and not literal_first and _RELEASE.fullmatch(prefix)
    literals = {literal} if wildcard else _readings(literal)
    lefts, rights = (literals, values) if literal_first else (values, literals)
    answers = {
        Specifier(f"{operator}{right}").contains(left, prereleases=True)
        for left in lefts
        for right in rights
    }
    return answers.pop() if len(answers) == 1 else None


def _judge(match: re.Match[str], env: dict[str, str]) -> bool | None:
    """One comparison of a variable with a literal; None when it is not certain."""
    left, right = match["left"], match["right"]
    operator = " ".join(match["operator"].split())
    literal_first = left[0] in "'\""
    if literal_first == (right[0] in "'\""):
        return None  # two literals or two variables
    literal, name = (left, right) if literal_first else (right, left)
    name = name.replace(".", "_")
    name = _ALIASES.get(name, name)
    if name not in env or "\\" in literal:
        return None  # packaging reads escapes in a literal, PEP 508 has none
    try:
        if name in _VERSION_NAMES:
            return _judge_version(
                env[name], operator, literal[1:-1], literal_first=literal_first
            )
        certain = operator in ("==", "!=", "in", "not in")
        return Marker(match[0]).evaluate(env) if certain else None
    except ValueError:
        return None


def evaluate_marker(text: str, env: dict[str, str] | None = None) -> bool | None:
    """The marker's value on this interpreter; None when it is not certain.

    No marker negates a part of itself. So with `and` and `or` the answer is certain
    when it is the same with every unknown comparison false as with every one true.
    """
    known = marker_environment() if env is None else env
    try:
        # The whole must be a marker, whatever one half of it says. A warning about an
        # escape would quote it.
        with warnings.catch_warnings(action="ignore"):
            Marker(text)
        if not _AROUND.fullmatch(_COMPARISON.sub("", text)):
            return None
        judged = {
            match[0]: _judge(match, known) for match in _COMPARISON.finditer(text)
        }

        def answer(unknown: bool) -> bool:
            def replace(match: re.Match[str]) -> str:
                verdict = judged[match[0]]
                return _KNOWN[unknown if verdict is None else verdict]

            return Marker(_COMPARISON.sub(replace, text)).evaluate({"extra": "t"})

        lowest, highest = answer(False), answer(True)
    except (ValueError, RecursionError):
        return None
    return lowest if lowest is highest else None
