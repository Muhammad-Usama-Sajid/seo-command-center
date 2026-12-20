"""Minimal, surgical YAML frontmatter editing for Markdown/MDX content files.

Only the one top-level key being changed is rewritten; every other byte of the file is
kept, so diffs in the site's Git history stay small and reviewable. Every edit is parsed
back and checked before it is returned: a file this module cannot edit safely is refused,
never guessed at.
"""

from __future__ import annotations

import json
import re

import yaml

FENCE = "---"
BOM = "\ufeff"
# key:   "key":   'key':
_KEY = re.compile(r"""^(?:"([^"\n]+)"|'([^'\n]+)'|([A-Za-z_][\w-]*))\s*:""")


class FrontmatterError(ValueError):
    pass


def _split(text: str) -> tuple[list[str], int, int]:
    """Lines of the file (without a BOM) plus the indexes of the opening and closing fences."""
    lines = text.removeprefix(BOM).splitlines(keepends=True)
    if not lines or lines[0].rstrip() != FENCE:
        raise FrontmatterError("file has no YAML frontmatter (must start with ---)")
    for i in range(1, len(lines)):
        if lines[i].rstrip() == FENCE:
            return lines, 0, i
    raise FrontmatterError("frontmatter is not closed with ---")


def read(text: str) -> dict:
    lines, start, end = _split(text)
    try:
        data = yaml.safe_load("".join(lines[start + 1:end])) or {}
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"frontmatter is not valid YAML: {exc}") from None
    if not isinstance(data, dict):
        raise FrontmatterError("frontmatter is not a mapping")
    return data


def _key_of(line: str) -> str | None:
    m = _KEY.match(line)
    return next((g for g in m.groups() if g is not None), None) if m else None


def _key_spans(lines: list[str], start: int, end: int, key: str) -> list[tuple[int, int]]:
    """[first, last) line ranges holding `key` and its indented/continuation lines."""
    spans = []
    for i in range(start + 1, end):
        if _key_of(lines[i]) == key:
            j = i + 1
            while j < end and (lines[j][:1] in (" ", "\t") or not lines[j].strip()):
                j += 1
            # Do not swallow trailing blank lines that separate keys.
            while j > i + 1 and not lines[j - 1].strip():
                j -= 1
            spans.append((i, j))
    return spans


def _render(key: str, value) -> str:
    # JSON is valid YAML, quotes safely and keeps everything on one line.
    return f"{key}: {json.dumps(value, ensure_ascii=False)}"


def set_key(text: str, key: str, value) -> str:
    """Set (or add) a top-level key. value=None removes the key."""
    bom = BOM if text.startswith(BOM) else ""
    before = read(text)
    lines, start, end = _split(text)
    newline = "\r\n" if lines[0].endswith("\r\n") else "\n"
    spans = _key_spans(lines, start, end, key)
    if len(spans) > 1:
        raise FrontmatterError(f"the key {key!r} appears {len(spans)} times in the frontmatter; fix the file by hand")
    if key in before and not spans:
        raise FrontmatterError(f"cannot find where {key!r} is written in the frontmatter (unusual YAML); "
                               "edit the file by hand")
    if value is None:
        if spans:
            del lines[spans[0][0]:spans[0][1]]
    else:
        new = _render(key, value) + newline
        if spans:
            lines[spans[0][0]:spans[0][1]] = [new]
        else:
            lines.insert(end, new)
    out = bom + "".join(lines)

    # Never hand back a file that does not say exactly what was intended.
    after = read(out)
    expected = {k: v for k, v in before.items() if k != key}
    if value is not None:
        expected[key] = value
    if after != expected:
        raise FrontmatterError(f"editing {key!r} would change other parts of the frontmatter; edit the file by hand")
    return out


def body_of(text: str) -> str:
    lines, _, end = _split(text)
    return "".join(lines[end + 1:])


def replace_body(text: str, body: str) -> str:
    bom = BOM if text.startswith(BOM) else ""
    lines, _, end = _split(text)
    return bom + "".join(lines[: end + 1]) + body
