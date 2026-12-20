from __future__ import annotations

import pytest

from scc import frontmatter as fm

DOC = """---
title: Old title
description: >
  A folded
  description
tags: [a, b]

draft: false
---
# Body

title: not frontmatter
"""


def test_read():
    data = fm.read(DOC)
    assert data["title"] == "Old title"
    assert data["description"] == "A folded description\n"
    assert data["tags"] == ["a", "b"]


def test_replace_only_touches_one_key():
    out = fm.set_key(DOC, "title", 'New "quoted" title: yes')
    assert fm.read(out)["title"] == 'New "quoted" title: yes'
    assert out.replace('title: "New \\"quoted\\" title: yes"', "title: Old title") == DOC


def test_replace_multiline_value_and_keep_blank_separator():
    out = fm.set_key(DOC, "description", "Short.")
    assert fm.read(out)["description"] == "Short."
    assert "A folded" not in out
    assert "\n\ndraft: false" in out
    assert out.endswith("title: not frontmatter\n")  # body untouched


def test_add_and_remove_key():
    out = fm.set_key(DOC, "canonical", "https://x.test/a/")
    assert fm.read(out)["canonical"] == "https://x.test/a/"
    assert out.index("canonical") < out.index("# Body")
    assert fm.set_key(out, "canonical", None) == DOC


def test_structured_value():
    out = fm.set_key(DOC, "schema", {"@type": "Organization", "name": "Ex"})
    assert fm.read(out)["schema"] == {"@type": "Organization", "name": "Ex"}


def test_crlf_preserved():
    crlf = DOC.replace("\n", "\r\n")
    out = fm.set_key(crlf, "title", "T")
    assert "\r\n" in out and "\n" not in out.replace("\r\n", "")


@pytest.mark.parametrize("bad", ["# no frontmatter\n", "---\ntitle: x\n", "---\n- a list\n---\n"])
def test_errors(bad):
    with pytest.raises(fm.FrontmatterError):
        fm.read(bad)
