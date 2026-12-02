import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

from .model import AgentError

_SECRET_WORD = r"api[_ -]?key|access[_-]?token|token|password|secret"
# A secret word may end a name or be followed by a camelCase component.
_SECRET_NAME = (
    rf"(?=[a-z0-9_-]*?(?:{_SECRET_WORD}|secret[_-]?access[_-]?key)"
    r"(?:(?-i:[A-Z])|(?![\w-])))[a-z0-9_-]++(?: (?<=api )key)?+(?![\w-])"
)
_HORIZONTAL_SPACE = r"[^\S\r\n]*+"
_IDENTIFIER = r"[a-z_]\w*+"
_ANNOTATED_CODE = (
    rf"{_IDENTIFIER}(?:\.{_IDENTIFIER})*+"
    rf"(?:{_HORIZONTAL_SPACE}\(|(?=[\s,;\)\]\}}#]|$))"
)
_SECRET = re.compile(
    r"(?i)\b(?:sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9_]{12,}|"
    r"github_pat_[a-z0-9_]{12,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"aiza[a-z0-9_-]{35}|xox[baprs]-[a-z0-9-]{12,}|"
    r"glpat-[a-z0-9_-]{20,}|npm_[a-z0-9]{36}|hf_[a-z0-9]{20,}|"
    r"sk_(?:live|test)_[a-z0-9]{12,})"
    r"|(?<![\w-])eyJ[a-z0-9_-]++\.[a-z0-9_-]++\.[a-z0-9_-]+"
    r"|(?<![\w-])(?:authorization\s*+:\s*+basic\s++|bearer\s++)"
    r"""(?:\\?["'])?[a-z0-9._~+/=-]{8,}"""
    r"|(?<![\w-])" + _SECRET_NAME + rf"""(?:\\?["'])?{_HORIZONTAL_SPACE}"""
    # An equals sign touching the identifier can be part of a secret value.
    # Treat it as an assignment only when a quoted value follows.
    rf"(?>(?P<annotation>:{_HORIZONTAL_SPACE}{_IDENTIFIER}"
    rf"(?:[^\S\r\n]++={_HORIZONTAL_SPACE}(?=[^\s=#])"
    rf"""|={_HORIZONTAL_SPACE}(?=\\?["'])))|[:=]\s*+)"""
    + rf"(?(annotation)(?!{_ANNOTATED_CODE}))"
    + r"""(?:\\?"[^"\r\n]{6,}+"|\\?'[^'\r\n]{6,}+'|(?:\\?["'])?[^\s"',;]{8,}+)"""
    r"""|://[^\s:/@<>"']+:[^\s/@<>"']+@"""
)
_SECRET_FIELD = re.compile(_SECRET_NAME, re.I)
_KEY_MARKER = re.compile(
    r"-----(BEGIN|END) ((?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?)-----"
)
_WORD = re.compile(r"""[^\s"'`]+""")
_QUOTED = re.compile(r"""(?:"([^"\r\n]*)"|'([^'\r\n]*)')""")
_PATH_START = re.compile(
    r"(?<![\w./])_*+(?:file:///*(?:[a-z]:/+)?|/{1,2}\?/(?:[a-z]:/+)?|[a-z]:/+|/+|[\w.]++/)",
    re.I,
)
_REMOTE_URL = re.compile(
    r"""(?<![\w.+-])(?!(?:file|[a-z])://)[a-z][a-z0-9.+-]*+://[^\s"'<>`]*""", re.I
)
_MARKUP = """*_[](){}<>"'`,;:!#$@~"""
_DOTDOT = re.compile(r"(?:^|/)\.\.(?:/|$)")
_DRIVE = re.compile(r"^[a-z]:/", re.I)
_BASH_DRIVE = re.compile(r"^/(?:cygdrive/)?([a-z])(?=/)", re.I)
_REDACTED = "[REDACTED]"


def redact(text: str) -> str:
    pieces: list[str] = []
    start = 0
    key = None
    for marker in _KEY_MARKER.finditer(text):
        action, label = marker.groups()
        if action == "BEGIN" and key is None:
            pieces.extend((text[start : marker.start()], _REDACTED))
            key = label
        elif action == "END" and key == label:
            start = marker.end()
            key = None
    if key is None:
        pieces.append(text[start:])
    return _SECRET.sub(_REDACTED, "".join(pieces))


def _clean(value: object) -> object:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {
            redact(key): _REDACTED if _SECRET_FIELD.fullmatch(key) else _clean(item)
            for key, item in cast("dict[str, object]", value).items()
        }
    if isinstance(value, list):
        return [_clean(item) for item in cast("list[object]", value)]
    return value


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in cast("dict[str, object]", value).items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in cast("list[object]", value):
            yield from _strings(item)


def _path_spans(text: str) -> Iterator[tuple[int, int]]:
    yield 0, len(text)
    for quoted in _QUOTED.finditer(text):
        yield quoted.span(1 if quoted[1] is not None else 2)
    for word in _WORD.finditer(text):
        begin, end = word.span()
        yield begin, end
        starts = _PATH_START.finditer(text, begin, end)
        first = next(starts, None)
        if first is None:
            continue
        start = first.start()
        if start != begin:
            yield start, end
        for following in starts:
            yield start, following.start()
            start = following.start()
        if start != first.start():
            yield start, end


def _path_prefix(path: Path) -> str:
    # A trailing separator makes prefix comparisons respect component boundaries.
    return os.path.join(os.path.normcase(os.path.normpath(path)), "")


def _location(value: str, worktree: Path) -> str | None:
    if value[:7].lower() == "file://":
        value = value[7:]
        if value[:10].lower() == "localhost/":
            value = value[9:]
        elif os.name == "nt" and not value.startswith("/") and not _DRIVE.match(value):
            value = "//" + value
        if os.name == "nt" and _DRIVE.match(value.lstrip("/")):
            value = value.lstrip("/")
    if value.startswith(("//?/", "/?/")):
        value = value.partition("?/")[2]
        if value[:4].lower() == "unc/":
            value = "//" + value[4:]
    if os.name == "nt":
        value = _BASH_DRIVE.sub(r"\1:", value)
    elif value.startswith("//"):
        value = "/" + value.lstrip("/")
    drive = _DRIVE.match(value)
    if drive and os.name != "nt":
        return None
    if not (drive or value.startswith("/") or _DOTDOT.search(value)):
        return None
    return _path_prefix(worktree / value)


def _forbidden(
    text: str,
    worktree: Path,
    roots: tuple[str, ...],
    allowed: tuple[str, ...],
    components: re.Pattern[str] | None,
) -> bool:
    text = _REMOTE_URL.sub(" ", text.replace("\x00", " ").replace("\\", "/")).strip()
    # Keep offsets while shielding spaces and punctuation belonging to a root name.
    marked = components.sub(lambda m: "x" * len(m[0]), text) if components else text
    for start, end in _path_spans(marked):
        candidate = text[start:end]
        token = marked[start:end].lstrip(_MARKUP)
        left = end - len(token)
        token = token.rstrip(_MARKUP)
        if token.rsplit("/", 1)[-1] not in {".", ".."}:
            token = token.rstrip(_MARKUP + ".")
        bare = text[left : left + len(token)]
        # A wrapper on a relative path can itself look like a worktree directory.
        # Interpret the unwrapped mention first, including a terminal . or .. segment.
        for value in (bare, candidate) if bare != candidate else (bare,):
            location = _location(value, worktree)
            if location is None:
                continue
            if location.startswith(allowed):
                break
            if location.startswith(roots):
                return True
    return False


def inspect_output(
    data: bytes,
    worktree: Path,
    roots: Sequence[Path],
    allowed: Sequence[Path] = (),
    *,
    visit: Callable[[Mapping[str, object], Mapping[str, object]], None] | None = None,
) -> tuple[bytes, Mapping[str, object], bool, bool]:
    forbidden_paths = tuple(map(_path_prefix, roots))
    allowed_paths = tuple(map(_path_prefix, allowed))
    components = {
        part
        for root in (*roots, *allowed)
        for part in root.parts
        if part != root.anchor and not part.isalnum()
    }
    component_pattern = (
        re.compile(
            "|".join(map(re.escape, sorted(components, key=len, reverse=True))),
            re.I if os.name == "nt" else 0,
        )
        if components
        else None
    )
    saved = bytearray()
    final: Mapping[str, object] = {}
    readable, forbidden = True, False
    for line in data.splitlines():
        try:
            row: object = json.loads(line.decode("utf-8"))
            if not isinstance(row, dict):
                raise ValueError
            row = cast("dict[str, object]", row)
            # Scan decoded strings, including paths with escaped characters.
            if roots and not forbidden:
                forbidden = any(
                    _forbidden(
                        s, worktree, forbidden_paths, allowed_paths, component_pattern
                    )
                    for s in _strings(row)
                )
            safe = cast("dict[str, object]", _clean(row))
            serialized = json.dumps(safe, ensure_ascii=True, allow_nan=False)
            final = safe if safe.get("type") == "result" else {}
            if visit is not None:
                visit(row, safe)
            saved.extend(serialized.encode("ascii"))
            saved.append(10)
        except (ValueError, RecursionError):
            readable = False
            final = {}
            if roots and not forbidden:
                forbidden = _forbidden(
                    line.decode("utf-8", errors="replace"),
                    worktree,
                    forbidden_paths,
                    allowed_paths,
                    component_pattern,
                )
    return bytes(saved), final, readable, forbidden


def write_atomic(path: Path, data: bytes) -> None:
    if path.parent.resolve() != path.parent:
        raise AgentError("The state directory is redirected.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def store_transcript(path: Path, data: bytes) -> str:
    if any((folder / ".git").exists() for folder in path.parents):
        raise AgentError("The transcript must be outside Git checkouts.")
    write_atomic(path, data)
    return hashlib.sha256(data).hexdigest()
