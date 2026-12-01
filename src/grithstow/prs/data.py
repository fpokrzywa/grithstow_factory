import json
import math
from typing import cast

from .model import PrError

LIMIT = 2 * 1024 * 1024


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise PrError("Duplicate JSON field.")
        result[key] = value
    return result


def _constant(_: str) -> object:
    raise PrError("Invalid JSON constant.")


def _float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise PrError("Invalid JSON number.")
    return parsed


def parse(data: bytes) -> object:
    if len(data) > LIMIT:
        raise PrError("PR data exceeds the size limit.")
    try:
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_pairs,
            parse_constant=_constant,
            parse_float=_float,
        )
    except (ValueError, RecursionError):
        pass
    raise PrError("Invalid PR JSON.")


def record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise PrError("Expected a PR object.")
    return cast("dict[str, object]", value)


def array(value: object) -> list[object]:
    if not isinstance(value, list):
        raise PrError("Expected a PR array.")
    return cast("list[object]", value)


def string(value: object) -> str:
    if not isinstance(value, str):
        raise PrError("Expected PR text.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        pass
    else:
        return value
    raise PrError("Invalid PR text.")


def number(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise PrError("Invalid PR number.")
    return value


def marked(marker: str, body: str) -> bool:
    return body.partition("\n")[0] == marker


def comment_body(marker: str, body: str) -> str:
    if not marker.strip() or len(marker.splitlines()) != 1 or marker != marker.strip():
        raise PrError("Invalid PR comment marker.")
    return body if marked(marker, body) else f"{marker}\n{body}"
