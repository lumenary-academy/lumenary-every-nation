"""A small, strict parser for the YAML subset used in Lumenary frontmatter.

The standard library has no YAML parser, and the tool must not depend on one.
Lumenary frontmatter uses only: block mappings, block sequences, flow
sequences and flow mappings on one line, plain, single-quoted and
double-quoted scalars, and comments. Anything else (block scalars, anchors,
tags, multi-line scalars) raises :class:`YamlError`, and the job is skipped
rather than guessed at.

Every scalar and flow collection records the line and column where its value
starts, so that translated values can be written back in place without
reformatting the rest of the frontmatter.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


class YamlError(ValueError):
    pass


@dataclass
class Node:
    kind: str  # "map", "seq", "scalar"
    value: Any  # list[(key, Node)] for map, list[Node] for seq, str for scalar
    line: int  # 0-based line of the value
    col: int  # 0-based column where the value starts (for inline values)
    style: str = "plain"  # scalar: plain | single | double; collections: block | flow
    inline: bool = True  # True when the value starts on `line` at `col`

    def to_py(self) -> Any:
        if self.kind == "map":
            return {k: v.to_py() for k, v in self.value}
        if self.kind == "seq":
            return [v.to_py() for v in self.value]
        if self.style == "plain":
            return resolve_plain(self.value)
        return self.value


_INT = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$|^0x[0-9a-fA-F_]+$|^0o[0-7_]+$|^0b[01_]+$")
_FLOAT = re.compile(r"^[-+]?(\.[0-9]+|[0-9][0-9_]*(\.[0-9_]*)?)([eE][-+]?[0-9]+)?$|^[-+]?\.(inf|Inf|INF)$|^\.(nan|NaN|NAN)$")


def resolve_plain(text: str) -> Any:
    """Resolve a plain scalar the way the YAML 1.2 core schema (and js-yaml) does."""
    if text in ("", "~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if _INT.match(text):
        t = text.replace("_", "")
        try:
            if t.startswith(("0x", "0o", "0b")):
                return int(t, 0)
            return int(t)
        except ValueError:
            return text
    if _FLOAT.match(text) and any(c.isdigit() for c in text):
        try:
            return float(text.replace("_", ""))
        except ValueError:
            return text
    return text


def _indent(line: str) -> int:
    n = 0
    for ch in line:
        if ch == " ":
            n += 1
        elif ch == "\t":
            raise YamlError("tabs are not allowed for indentation")
        else:
            break
    return n


def _is_blank_or_comment(line: str) -> bool:
    s = line.strip()
    return s == "" or s.startswith("#")


_DQ_ESCAPES = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v", "f": "\f",
    "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", "N": "\x85",
    "_": "\xa0", "L": " ", "P": " ",
}


def _parse_double(s: str, i: int) -> tuple[str, int]:
    """Parse a double-quoted scalar starting at s[i] == '"'. Returns (value, index after quote)."""
    assert s[i] == '"'
    out = []
    i += 1
    while i < len(s):
        ch = s[i]
        if ch == '"':
            return "".join(out), i + 1
        if ch == "\\":
            if i + 1 >= len(s):
                break
            e = s[i + 1]
            if e in _DQ_ESCAPES:
                out.append(_DQ_ESCAPES[e])
                i += 2
                continue
            width = {"x": 2, "u": 4, "U": 8}.get(e)
            if width:
                hexs = s[i + 2 : i + 2 + width]
                if len(hexs) != width or not re.fullmatch(r"[0-9a-fA-F]+", hexs):
                    raise YamlError(f"bad escape \\{e}{hexs}")
                out.append(chr(int(hexs, 16)))
                i += 2 + width
                continue
            raise YamlError(f"unknown escape \\{e}")
        out.append(ch)
        i += 1
    raise YamlError("unterminated double-quoted string (multi-line strings are not supported)")


def _parse_single(s: str, i: int) -> tuple[str, int]:
    assert s[i] == "'"
    out = []
    i += 1
    while i < len(s):
        ch = s[i]
        if ch == "'":
            if i + 1 < len(s) and s[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            return "".join(out), i + 1
        out.append(ch)
        i += 1
    raise YamlError("unterminated single-quoted string (multi-line strings are not supported)")


def _rest_is_comment(s: str, i: int) -> bool:
    rest = s[i:]
    if rest.strip() == "":
        return True
    return rest[0] in " \t" and rest.strip().startswith("#")


def _plain_until(s: str, i: int, stops: str) -> tuple[str, int]:
    """Read a plain scalar from s[i:], stopping at ' #', at ': ' and at any char in `stops`."""
    j = i
    while j < len(s):
        ch = s[j]
        if ch in stops:
            break
        if ch == "#" and j > i and s[j - 1] in " \t":
            break
        if ch == ":" and (j + 1 == len(s) or s[j + 1] in " \t" or (stops and s[j + 1] in stops)):
            if not stops:
                raise YamlError(f"plain value contains ': ' (quote it): {s.strip()!r}")
            break
        j += 1
    return s[i:j].rstrip(), j


class _Flow:
    """Parser for one-line flow collections: [a, "b", {k: v}]."""

    def __init__(self, s: str, line: int):
        self.s = s
        self.line = line

    def ws(self, i: int) -> int:
        while i < len(self.s) and self.s[i] in " \t":
            i += 1
        return i

    def value(self, i: int) -> tuple[Node, int]:
        i = self.ws(i)
        if i >= len(self.s):
            raise YamlError("flow collection is not closed on the same line")
        ch = self.s[i]
        if ch == "[":
            return self.seq(i)
        if ch == "{":
            return self.map(i)
        if ch == '"':
            v, j = _parse_double(self.s, i)
            return Node("scalar", v, self.line, i, "double"), j
        if ch == "'":
            v, j = _parse_single(self.s, i)
            return Node("scalar", v, self.line, i, "single"), j
        v, j = _plain_until(self.s, i, ",]}")
        return Node("scalar", v, self.line, i, "plain"), j

    def seq(self, i: int) -> tuple[Node, int]:
        start = i
        items: list[Node] = []
        i = self.ws(i + 1)
        if i < len(self.s) and self.s[i] == "]":
            return Node("seq", items, self.line, start, "flow"), i + 1
        while True:
            node, i = self.value(i)
            items.append(node)
            i = self.ws(i)
            if i >= len(self.s):
                raise YamlError("flow sequence is not closed on the same line")
            if self.s[i] == ",":
                i = self.ws(i + 1)
                if i < len(self.s) and self.s[i] == "]":
                    return Node("seq", items, self.line, start, "flow"), i + 1
                continue
            if self.s[i] == "]":
                return Node("seq", items, self.line, start, "flow"), i + 1
            raise YamlError(f"unexpected {self.s[i]!r} in flow sequence")

    def map(self, i: int) -> tuple[Node, int]:
        start = i
        items: list[tuple[str, Node]] = []
        i = self.ws(i + 1)
        if i < len(self.s) and self.s[i] == "}":
            return Node("map", items, self.line, start, "flow"), i + 1
        while True:
            i = self.ws(i)
            if i < len(self.s) and self.s[i] in "\"'":
                key, i = (_parse_double if self.s[i] == '"' else _parse_single)(self.s, i)
            else:
                key, i = _plain_until(self.s, i, ",}:")
            i = self.ws(i)
            if i >= len(self.s) or self.s[i] != ":":
                raise YamlError("expected ':' in flow mapping")
            node, i = self.value(i + 1)
            items.append((key, node))
            i = self.ws(i)
            if i >= len(self.s):
                raise YamlError("flow mapping is not closed on the same line")
            if self.s[i] == ",":
                i += 1
                continue
            if self.s[i] == "}":
                return Node("map", items, self.line, start, "flow"), i + 1
            raise YamlError(f"unexpected {self.s[i]!r} in flow mapping")


def _inline_value(s: str, i: int, line: int) -> Node:
    """Parse the value that starts at s[i] and must end on this line."""
    ch = s[i]
    if ch in "[{":
        node, j = _Flow(s, line).value(i)
    elif ch == '"':
        v, j = _parse_double(s, i)
        node = Node("scalar", v, line, i, "double")
    elif ch == "'":
        v, j = _parse_single(s, i)
        node = Node("scalar", v, line, i, "single")
    elif ch in "|>":
        raise YamlError("block scalars (| and >) are not supported")
    elif ch in "&*!":
        raise YamlError("anchors, aliases and tags are not supported")
    else:
        v, j = _plain_until(s, i, "")
        node = Node("scalar", v, line, i, "plain")
        return node
    if not _rest_is_comment(s, j):
        raise YamlError(f"unexpected text after value: {s[j:].strip()!r}")
    return node


_KEY = re.compile(r"""^(?P<key>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s#'"\[\]{},:-][^:#]*?|-[^\s:#][^:#]*?)\s*:(?=\s|$)""")


class _Block:
    def __init__(self, lines: list[str]):
        self.lines = lines

    def skip(self, i: int) -> int:
        while i < len(self.lines) and _is_blank_or_comment(self.lines[i]):
            i += 1
        return i

    def parse(self) -> Node:
        i = self.skip(0)
        if i >= len(self.lines):
            return Node("map", [], 0, 0, "block", False)
        node, i = self.block(i, _indent(self.lines[i]))
        i = self.skip(i)
        if i < len(self.lines):
            raise YamlError(f"unexpected content at line {i + 1}: {self.lines[i].strip()!r}")
        return node

    def block(self, i: int, indent: int) -> tuple[Node, int]:
        s = self.lines[i]
        body = s[indent:]
        if body == "-" or body.startswith("- "):
            return self.seq(i, indent)
        if _KEY.match(body):
            return self.map(i, indent)
        raise YamlError(f"unsupported YAML at line {i + 1}: {s.strip()!r}")

    def key_value(self, i: int, col: int) -> tuple[str, Node, int]:
        """Parse `key: value` whose key starts at column `col` of line i."""
        s = self.lines[i]
        m = _KEY.match(s[col:])
        if not m:
            raise YamlError(f"expected 'key:' at line {i + 1}: {s.strip()!r}")
        raw = m.group("key")
        if raw.startswith('"'):
            key, _ = _parse_double(raw, 0)
        elif raw.startswith("'"):
            key, _ = _parse_single(raw, 0)
        else:
            key = raw.strip()
        j = col + m.end()
        while j < len(s) and s[j] in " \t":
            j += 1
        if j < len(s) and s[j] != "#":
            return key, _inline_value(s, j, i), i + 1
        # value on following lines
        nxt = self.skip(i + 1)
        if nxt < len(self.lines):
            ind = _indent(self.lines[nxt])
            body = self.lines[nxt][ind:]
            if ind > col or (ind == col and (body == "-" or body.startswith("- "))):
                node, end = self.block(nxt, ind)
                return key, node, end
        return key, Node("scalar", "", i, len(s), "plain", True), i + 1

    def map(self, i: int, indent: int, first_col: int | None = None) -> tuple[Node, int]:
        items: list[tuple[str, Node]] = []
        seen: set[str] = set()
        start = i
        col = indent if first_col is None else first_col
        while True:
            key, node, i = self.key_value(i, col)
            if key in seen:
                raise YamlError(f"duplicate key {key!r}")
            seen.add(key)
            items.append((key, node))
            col = indent
            i2 = self.skip(i)
            if i2 >= len(self.lines):
                return Node("map", items, start, indent, "block", False), i2
            ind = _indent(self.lines[i2])
            if ind < indent:
                return Node("map", items, start, indent, "block", False), i2
            if ind > indent:
                raise YamlError(f"bad indentation at line {i2 + 1}: {self.lines[i2].strip()!r}")
            body = self.lines[i2][ind:]
            if body == "-" or body.startswith("- "):
                return Node("map", items, start, indent, "block", False), i2
            i = i2

    def seq(self, i: int, indent: int) -> tuple[Node, int]:
        items: list[Node] = []
        start = i
        while True:
            s = self.lines[i]
            j = indent + 1
            while j < len(s) and s[j] == " ":
                j += 1
            if j >= len(s) or s[j] == "#":
                # nested block on the next lines
                nxt = self.skip(i + 1)
                if nxt < len(self.lines) and _indent(self.lines[nxt]) > indent:
                    node, i = self.block(nxt, _indent(self.lines[nxt]))
                else:
                    node, i = Node("scalar", "", i, len(s), "plain"), i + 1
            elif _KEY.match(s[j:]) and not s[j] in "\"'[{" or (s[j] in "\"'" and _KEY.match(s[j:])):
                node, i = self.map(i, j, first_col=j)
            elif s[j] == "-" and (j + 1 == len(s) or s[j + 1] == " "):
                raise YamlError("nested sequences on one line are not supported")
            else:
                node, i = _inline_value(s, j, i), i + 1
            items.append(node)
            i2 = self.skip(i)
            if i2 >= len(self.lines):
                return Node("seq", items, start, indent, "block", False), i2
            ind = _indent(self.lines[i2])
            body = self.lines[i2][ind:]
            if ind == indent and (body == "-" or body.startswith("- ")):
                i = i2
                continue
            if ind > indent:
                raise YamlError(f"bad indentation at line {i2 + 1}: {self.lines[i2].strip()!r}")
            return Node("seq", items, start, indent, "block", False), i2


def parse(text: str) -> Node:
    """Parse frontmatter text (without the --- lines) into a Node tree."""
    lines = text.split("\n")
    lines = [ln.rstrip("\r") for ln in lines]
    return _Block(lines).parse()


def loads(text: str) -> Any:
    return parse(text).to_py()


# ---------------------------------------------------------------------------
# Writing values back
# ---------------------------------------------------------------------------

_PLAIN_UNSAFE_START = set("-?:,[]{}#&*!|>'\"%@`")


def scalar(value: Any) -> str:
    """Render a Python value as a YAML scalar that parses back to the same value."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    text = str(value)
    if (
        text
        and text == text.strip()
        and text[0] not in _PLAIN_UNSAFE_START
        and ": " not in text
        and " #" not in text
        and not text.endswith(":")
        and "\n" not in text
        and "\t" not in text
        and resolve_plain(text) == text
        and not re.match(r"^\d{4}-\d\d-\d\d", text)
        and all(ch.isprintable() for ch in text)
    ):
        return text
    return json.dumps(text, ensure_ascii=False)


def flow_seq(values: list[Any]) -> str:
    return "[" + ", ".join(json.dumps(v, ensure_ascii=False) if isinstance(v, str) else scalar(v) for v in values) + "]"


@dataclass
class Replacement:
    line: int
    col: int
    text: str


@dataclass
class Rewriter:
    """Collects in-place replacements for scalar values and applies them."""

    text: str
    replacements: list[Replacement] = field(default_factory=list)

    def set_scalar(self, node: Node, value: str) -> None:
        if node.kind != "scalar" or not node.inline:
            raise YamlError("can only replace inline scalar values")
        self.replacements.append(Replacement(node.line, node.col, scalar(value)))

    def set_flow_seq(self, node: Node, values: list[str]) -> None:
        if node.kind != "seq" or node.style != "flow":
            raise YamlError("can only replace flow sequences")
        self.replacements.append(Replacement(node.line, node.col, flow_seq(values)))

    def apply(self) -> str:
        lines = self.text.split("\n")
        done: set[int] = set()
        for r in sorted(self.replacements, key=lambda r: (r.line, -r.col)):
            if r.line in done:
                raise YamlError("two replacements on one line")
            done.add(r.line)
            lines[r.line] = lines[r.line][: r.col] + r.text
        return "\n".join(lines)
