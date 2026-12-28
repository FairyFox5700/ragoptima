"""A deliberately tiny path language for mapping request/response fields.

Grammar (no evaluation, no filters, no functions)::

    path    := step ("." name | "[" index "]" | "[*]" | "['" key "']")*   (first step may be a bracket)
    name    := [A-Za-z0-9_-]+
    index   := -?[0-9]+

Examples: ``data.answer``, ``results[0].id``, ``results[*].text``, ``['weird key']``.
Nothing in a path is ever executed; a malformed path raises :class:`PathError`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

MAX_PATH_LENGTH = 200
MAX_SEGMENTS = 16
MAX_SET_INDEX = 63


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING: Any = _Missing()


class PathError(ValueError):
    """Malformed or unusable path."""


@dataclass(frozen=True)
class Segment:
    kind: str  # key | index | wildcard
    key: str = ""
    index: int = 0


_NAME = re.compile(r"[A-Za-z0-9_-]+")
_INDEX = re.compile(r"\[(-?[0-9]+)\]")
_QUOTED = re.compile(r"\[(?:'([^'\[\]\\]{1,64})'|\"([^\"\[\]\\]{1,64})\")\]")


@lru_cache(maxsize=512)
def parse_path(path: str) -> tuple[Segment, ...]:
    if not isinstance(path, str) or not path:
        raise PathError("path must be a non-empty string")
    if len(path) > MAX_PATH_LENGTH:
        raise PathError(f"path longer than {MAX_PATH_LENGTH} characters")
    segs: list[Segment] = []
    i, n = 0, len(path)
    first = True
    while i < n:
        c = path[i]
        if c == "[":
            if path.startswith("[*]", i):
                segs.append(Segment("wildcard"))
                i += 3
            elif (m := _INDEX.match(path, i)) is not None:
                segs.append(Segment("index", index=int(m.group(1))))
                i = m.end()
            elif (m := _QUOTED.match(path, i)) is not None:
                segs.append(Segment("key", key=m.group(1) or m.group(2)))
                i = m.end()
            else:
                raise PathError(f"invalid bracket expression at position {i} in {path!r}")
        else:
            if c == ".":
                if first:
                    raise PathError(f"path must not start with '.': {path!r}")
                i += 1
                if i >= n:
                    raise PathError(f"trailing '.' in {path!r}")
            elif not first:
                raise PathError(f"unexpected character {c!r} at position {i} in {path!r}")
            m = _NAME.match(path, i)
            if m is None:
                raise PathError(f"expected a field name at position {i} in {path!r}")
            segs.append(Segment("key", key=m.group(0)))
            i = m.end()
        first = False
        if len(segs) > MAX_SEGMENTS:
            raise PathError(f"path has more than {MAX_SEGMENTS} segments")
    return tuple(segs)


def validate_path(path: str, allow_wildcard: bool = True) -> None:
    segs = parse_path(path)
    if not allow_wildcard and any(s.kind == "wildcard" for s in segs):
        raise PathError(f"wildcards are not allowed in this path: {path!r}")


def _step(node: Any, seg: Segment) -> Any:
    if seg.kind == "key":
        if isinstance(node, dict) and seg.key in node:
            return node[seg.key]
        return MISSING
    if seg.kind == "index":
        if isinstance(node, list):
            try:
                return node[seg.index]
            except IndexError:
                return MISSING
        return MISSING
    raise PathError("wildcard not allowed here")


def get_value(data: Any, path: str, default: Any = MISSING) -> Any:
    """Single value at ``path`` or ``default`` (``MISSING`` unless given)."""
    node = data
    for seg in parse_path(path):
        node = _step(node, seg)
        if node is MISSING:
            return default
    return node


def get_all(data: Any, path: str) -> list[Any]:
    """All values matched by ``path`` (wildcards expand lists); missing -> empty list."""
    nodes = [data]
    for seg in parse_path(path):
        nxt: list[Any] = []
        for node in nodes:
            if seg.kind == "wildcard":
                if isinstance(node, list):
                    nxt.extend(node)
            else:
                v = _step(node, seg)
                if v is not MISSING:
                    nxt.append(v)
        nodes = nxt
    return nodes


def set_value(target: dict[str, Any], path: str, value: Any) -> None:
    """Set ``value`` at ``path`` inside ``target``, creating dicts/lists as needed."""
    segs = parse_path(path)
    node: Any = target
    for i, seg in enumerate(segs):
        last = i == len(segs) - 1
        if seg.kind == "wildcard":
            raise PathError(f"wildcards cannot be used to write values: {path!r}")
        if seg.kind == "index" and not (0 <= seg.index <= MAX_SET_INDEX):
            raise PathError(f"index {seg.index} not allowed when writing ({path!r})")
        nxt_seg = None if last else segs[i + 1]
        fresh: Any = value if last else ([] if nxt_seg is not None and nxt_seg.kind == "index" else {})
        if seg.kind == "key":
            if not isinstance(node, dict):
                raise PathError(f"conflict: expected an object at segment {seg.key!r} in {path!r}")
            if last:
                node[seg.key] = fresh
            else:
                existing = node.get(seg.key)
                if existing is None:
                    node[seg.key] = fresh
                    existing = fresh
                node = existing
        else:
            if not isinstance(node, list):
                raise PathError(f"conflict: expected a list at index {seg.index} in {path!r}")
            while len(node) <= seg.index:
                node.append(None)
            if last:
                node[seg.index] = fresh
            else:
                if node[seg.index] is None:
                    node[seg.index] = fresh
                node = node[seg.index]
        if not last and not isinstance(node, dict | list):
            raise PathError(f"conflict: {path!r} traverses a scalar value")
