"""Reading Lumenary MDX: frontmatter, source hashes, and a structural token stream.

The validator does not need a full MDX compiler. It needs to know, for a source
text and its translation, which parts must be copied unchanged (fenced code,
inline code, maths, component tags and their non-translatable attributes,
JSX expressions, link URLs) and where the prose is. :func:`tokenize` splits a
body into those parts in reading order.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

# Attributes whose values are human-readable text and are translated.
TRANSLATABLE_ATTRS = frozenset({"title", "subtitle", "caption", "term", "name", "alt", "aria-label", "ariaLabel"})


# ---------------------------------------------------------------------------
# Frontmatter (compatible with gray-matter, which the Lumenary site uses)
# ---------------------------------------------------------------------------


@dataclass
class Split:
    frontmatter: str | None  # text between the --- lines, without the delimiters
    body: str  # what gray-matter returns as `content`

    def join(self, frontmatter: str | None = None) -> str:
        fm = self.frontmatter if frontmatter is None else frontmatter
        if fm is None:
            return self.body
        return "---\n" + fm + "\n---\n" + self.body


def split_frontmatter(text: str) -> Split:
    """Split a file the way gray-matter does (``content`` is what the site hashes)."""
    if text.startswith("﻿"):
        text = text[1:]
    if not text.startswith("---") or text[3:4] == "-":
        return Split(None, text)
    rest = text[3:]
    first_nl = rest.find("\n")
    language = rest[: first_nl if first_nl != -1 else len(rest)].strip()
    if language:
        # "---yaml" style language markers are not used in Lumenary.
        rest = rest[len(rest[: first_nl if first_nl != -1 else len(rest)]) :]
    close = rest.find("\n---")
    if close == -1:
        return Split(rest.lstrip("\n"), "")
    matter = rest[:close]
    content = rest[close + 4 :]
    if content.startswith("\r"):
        content = content[1:]
    if content.startswith("\n"):
        content = content[1:]
    fm = matter[1:] if matter.startswith("\n") else matter
    return Split(fm.replace("\r\n", "\n"), content)


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def body_hash(file_text: str) -> str:
    """sourceHash of a canonical MDX file: sha256 of the body without frontmatter, 12 hex digits."""
    return short_hash(split_frontmatter(file_text).body)


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


@dataclass
class Attr:
    name: str
    kind: str  # "string", "expr", "bool"
    value: str  # the raw value: string contents, expression text with braces, or ""


@dataclass
class Tag:
    name: str
    closing: bool
    selfclosing: bool
    attrs: list[Attr]
    own_line: bool = False
    blank_before: bool = False
    blank_after: bool = False

    def label(self) -> str:
        if self.closing:
            return f"</{self.name}>"
        return f"<{self.name}{' /' if self.selfclosing else ''}>"


@dataclass
class Token:
    kind: str  # text, fence, code, math, dmath, tag, expr, autolink, badtag
    text: str
    start: int
    tag: Tag | None = None


_FENCE_OPEN = re.compile(r"^(?P<indent>[ \t]*)(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)$")


def fence_spans(text: str) -> list[tuple[int, int]]:
    """Character spans [start, end) of fenced code blocks, including the fence lines."""
    spans = []
    pos = 0
    lines = text.split("\n")
    offsets = []
    for ln in lines:
        offsets.append(pos)
        pos += len(ln) + 1
    i = 0
    while i < len(lines):
        m = _FENCE_OPEN.match(lines[i])
        if m and not (m.group("fence")[0] == "`" and "`" in m.group("info")):
            ch = m.group("fence")[0]
            n = len(m.group("fence"))
            j = i + 1
            close_re = re.compile(r"^[ \t]*" + re.escape(ch) + "{" + str(n) + r",}[ \t]*$")
            while j < len(lines) and not close_re.match(lines[j]):
                j += 1
            end_line = min(j, len(lines) - 1)
            start = offsets[i]
            end = offsets[end_line] + len(lines[end_line])
            spans.append((start, min(end, len(text))))
            i = end_line + 1
            continue
        i += 1
    return spans


_NAME = re.compile(r"[A-Za-z][\w.:-]*")
_ATTR_NAME = re.compile(r"[^\s=/>\"'{}<]+")


def _scan_expr(s: str, i: int) -> int | None:
    """s[i] == '{'. Return the index after the matching '}', or None."""
    depth = 0
    j = i
    while j < len(s):
        ch = s[j]
        if ch in "\"'`":
            k = j + 1
            while k < len(s) and s[k] != ch:
                if s[k] == "\\":
                    k += 1
                k += 1
            if k >= len(s):
                return None
            j = k + 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def parse_tag(s: str, i: int) -> tuple[Tag, int] | None:
    """Parse a JSX tag at s[i] == '<'. Return (tag, end) or None if it is not a tag."""
    j = i + 1
    closing = False
    if j < len(s) and s[j] == "/":
        closing = True
        j += 1
    m = _NAME.match(s, j)
    if not m:
        return None
    name = m.group(0)
    j = m.end()
    attrs: list[Attr] = []
    while True:
        k = j
        while k < len(s) and s[k] in " \t\r\n":
            k += 1
        if k >= len(s):
            return None
        if s.startswith("/>", k):
            return Tag(name, closing, True, attrs), k + 2
        if s[k] == ">":
            return Tag(name, closing, False, attrs), k + 1
        if k == j:  # attributes must be separated by whitespace
            return None
        if s[k] == "{":  # spread attribute {...props}
            end = _scan_expr(s, k)
            if end is None:
                return None
            attrs.append(Attr("{…}", "expr", s[k:end]))
            j = end
            continue
        am = _ATTR_NAME.match(s, k)
        if not am:
            return None
        aname = am.group(0)
        name_end = am.end()
        k = name_end
        while k < len(s) and s[k] in " \t":
            k += 1
        if k < len(s) and s[k] == "=":
            k += 1
            while k < len(s) and s[k] in " \t":
                k += 1
            if k >= len(s):
                return None
            q = s[k]
            if q in "\"'":
                end = s.find(q, k + 1)
                if end == -1:
                    return None
                attrs.append(Attr(aname, "string", s[k + 1 : end]))
                j = end + 1
            elif q == "{":
                end = _scan_expr(s, k)
                if end is None:
                    return None
                attrs.append(Attr(aname, "expr", s[k:end]))
                j = end
            else:
                return None
        else:
            attrs.append(Attr(aname, "bool", ""))
            j = name_end


_AUTOLINK = re.compile(r"<(https?://[^\s<>]+|mailto:[^\s<>]+)>")


def _find_unescaped(s: str, sub: str, i: int, stop_at_newline: bool) -> int:
    j = i
    while j < len(s):
        if s[j] == "\\":
            j += 2
            continue
        if stop_at_newline and s[j] == "\n":
            return -1
        if s.startswith(sub, j):
            return j
        j += 1
    return -1


def _scan_inline(s: str, base: int, out: list[Token]) -> None:
    """Tokenise a region with no fenced code."""
    buf: list[str] = []
    buf_start = base

    def flush(at: int) -> None:
        nonlocal buf, buf_start
        if buf:
            out.append(Token("text", "".join(buf), buf_start))
        buf = []
        buf_start = at

    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            if not buf:
                buf_start = base + i
            buf.append(s[i : i + 2])
            i += 2
            continue
        if ch == "`":
            run = len(s[i:]) - len(s[i:].lstrip("`"))
            ticks = "`" * run
            j = i + run
            found = -1
            while True:
                k = s.find(ticks, j)
                if k == -1:
                    break
                after = k + run
                if (k > 0 and s[k - 1] == "`") or (after < n and s[after] == "`"):
                    j = after
                    while j < n and s[j] == "`":
                        j += 1
                    continue
                if re.search(r"\n[ \t]*\n", s[i:k]):
                    break
                found = k
                break
            if found != -1:
                flush(base + i)
                out.append(Token("code", s[i : found + run], base + i))
                i = found + run
                buf_start = base + i
                continue
            if not buf:
                buf_start = base + i
            buf.append(ticks)
            i += run
            continue
        if ch == "$":
            if s.startswith("$$", i):
                k = _find_unescaped(s, "$$", i + 2, False)
                if k != -1:
                    flush(base + i)
                    out.append(Token("dmath", s[i : k + 2], base + i))
                    i = k + 2
                    buf_start = base + i
                    continue
            else:
                k = _find_unescaped(s, "$", i + 1, True)
                if k != -1:
                    flush(base + i)
                    out.append(Token("math", s[i : k + 1], base + i))
                    i = k + 1
                    buf_start = base + i
                    continue
            if not buf:
                buf_start = base + i
            buf.append(ch)
            i += 1
            continue
        if ch == "<":
            m = _AUTOLINK.match(s, i)
            if m:
                flush(base + i)
                out.append(Token("autolink", m.group(0), base + i))
                i = m.end()
                buf_start = base + i
                continue
            parsed = parse_tag(s, i)
            if parsed:
                tag, end = parsed
                flush(base + i)
                out.append(Token("tag", s[i:end], base + i, tag))
                i = end
                buf_start = base + i
                continue
            if i + 1 < n and (s[i + 1].isalpha() or s[i + 1] in "/!"):
                flush(base + i)
                out.append(Token("badtag", s[i : i + 2], base + i))
                i += 1
                buf_start = base + i
                continue
        if ch == "{":
            end = _scan_expr(s, i)
            flush(base + i)
            if end is None:
                out.append(Token("expr", "{", base + i))
                i += 1
            else:
                out.append(Token("expr", s[i:end], base + i))
                i = end
            buf_start = base + i
            continue
        if ch == "}":
            flush(base + i)
            out.append(Token("expr", "}", base + i))
            i += 1
            buf_start = base + i
            continue
        if not buf:
            buf_start = base + i
        buf.append(ch)
        i += 1
    flush(base + n)


def tokenize(body: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    for start, end in fence_spans(body):
        if start > pos:
            _scan_inline(body[pos:start], pos, tokens)
        tokens.append(Token("fence", body[start:end], start))
        pos = end
    if pos < len(body):
        _scan_inline(body[pos:], pos, tokens)
    _layout(body, tokens)
    return tokens


def _layout(body: str, tokens: list[Token]) -> None:
    """Record whether each tag stands on its own line, with blank lines around it."""
    for t in tokens:
        if t.kind != "tag" or t.tag is None:
            continue
        line_start = body.rfind("\n", 0, t.start) + 1
        end = t.start + len(t.text)
        line_end = body.find("\n", end)
        if line_end == -1:
            line_end = len(body)
        own = body[line_start : t.start].strip() == "" and body[end:line_end].strip() == ""
        t.tag.own_line = own
        if own:
            prev_end = line_start - 1
            prev_start = body.rfind("\n", 0, max(prev_end, 0)) + 1
            t.tag.blank_before = prev_end <= 0 or body[prev_start:prev_end].strip() == ""
            nxt_end = body.find("\n", line_end + 1)
            if nxt_end == -1:
                nxt_end = len(body)
            t.tag.blank_after = line_end >= len(body) or body[line_end + 1 : nxt_end].strip() == ""


# ---------------------------------------------------------------------------
# Segments: the prose between structural tokens
# ---------------------------------------------------------------------------

STRUCTURAL = frozenset({"fence", "tag", "expr"})
OBJ = "￼"  # stands for an inline token inside segment text


@dataclass
class Segment:
    text: str = ""  # prose, with OBJ where inline code or maths stood
    math: list[str] = field(default_factory=list)
    code: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    badtags: int = 0


_MD_LINK = re.compile(r"\]\(\s*<?([^\s)>]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_REF_DEF = re.compile(r"^[ \t]{0,3}\[[^\]]+\]:[ \t]*<?(\S+?)>?(?:[ \t].*)?$", re.M)
_BARE_URL = re.compile(r"(?<![(<\"'=/\w])(https?://[^\s<>()\[\]\"'`]+)")


def urls_in(text: str) -> list[str]:
    found = [m.group(1) for m in _MD_LINK.finditer(text)]
    found += [m.group(1) for m in _REF_DEF.finditer(text)]
    stripped = _MD_LINK.sub("]()", _REF_DEF.sub("", text))
    for m in _BARE_URL.finditer(stripped):
        found.append(m.group(1).rstrip(".,;:!?…»”’"))
    return found


def segments(tokens: list[Token]) -> tuple[list[Token], list[Segment]]:
    """Split a token stream into structural tokens and the prose segments between them.

    There is always one more segment than structural tokens.
    """
    structural: list[Token] = []
    segs: list[Segment] = [Segment()]
    for t in tokens:
        if t.kind in STRUCTURAL:
            structural.append(t)
            segs.append(Segment())
            continue
        seg = segs[-1]
        if t.kind == "text":
            seg.text += t.text
        elif t.kind in ("math", "dmath"):
            seg.math.append(t.text)
            seg.text += OBJ
        elif t.kind == "code":
            seg.code.append(t.text)
            seg.text += OBJ
        elif t.kind == "autolink":
            seg.urls.append(t.text[1:-1])
            seg.text += OBJ
        elif t.kind == "badtag":
            seg.badtags += 1
            seg.text += t.text
    for seg in segs:
        seg.urls.extend(urls_in(seg.text))
    return structural, segs


def math_in(text: str) -> list[str]:
    """Maths spans in a short Markdown string (an exercise prompt, a title)."""
    toks: list[Token] = []
    _scan_inline(text, 0, toks)
    return [t.text for t in toks if t.kind in ("math", "dmath")]


def inline_parts(text: str) -> Segment:
    """Maths, inline code and URLs of a short Markdown string."""
    toks: list[Token] = []
    _scan_inline(text, 0, toks)
    seg = Segment()
    for t in toks:
        if t.kind in ("math", "dmath"):
            seg.math.append(t.text)
            seg.text += OBJ
        elif t.kind == "code":
            seg.code.append(t.text)
            seg.text += OBJ
        elif t.kind == "autolink":
            seg.urls.append(t.text[1:-1])
            seg.text += OBJ
        else:
            seg.text += t.text
    seg.urls.extend(urls_in(seg.text))
    return seg


# ---------------------------------------------------------------------------
# Chunks for translation
# ---------------------------------------------------------------------------

_SECTION_LINE = re.compile(r"^<Section[\s>]")


def split_sections(body: str) -> list[str]:
    """Split a body at top-level ``<Section`` lines. The parts concatenate to `body`."""
    fences = fence_spans(body)

    def in_fence(pos: int) -> bool:
        return any(a <= pos < b for a, b in fences)

    cuts = [0]
    pos = 0
    for line in body.split("\n"):
        if _SECTION_LINE.match(line) and not in_fence(pos) and pos != 0:
            cuts.append(pos)
        pos += len(line) + 1
    cuts.append(len(body))
    parts = [body[a:b] for a, b in zip(cuts, cuts[1:])]
    # Text before the first section (usually a blank line) travels with it.
    if len(parts) > 1 and not _SECTION_LINE.match(parts[0].lstrip("\n")) and parts[0].strip() == "":
        parts[1] = parts[0] + parts[1]
        parts = parts[1:]
    return parts


def chunk_body(body: str, max_words: int = 1200) -> list[str]:
    """Group sections into chunks of at most about `max_words` words. Concatenation gives `body`."""
    parts = split_sections(body)
    chunks: list[str] = []
    current = ""
    for part in parts:
        if current and word_count(current) + word_count(part) > max_words:
            chunks.append(current)
            current = ""
        current += part
    if current or not chunks:
        chunks.append(current)
    return chunks
