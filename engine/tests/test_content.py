from __future__ import annotations

import random

from bs4 import BeautifulSoup

from scc import content
from scc.crawler import parse_html

LOREM = ("Our studio designs fast websites for small firms. We start with research, then wireframes, "
         "then a design system and finally the build. Every page is tested on real phones before launch. ")
MENU = "".join(f'<li><a href="/p{i}">Menu item {i}</a></li>' for i in range(12))


def page(body: str) -> str:
    return f"<html><head><title>t</title></head><body>{body}</body></html>"


def words(html: str) -> int:
    return len(content.main_text(BeautifulSoup(html, "html.parser")).split())


def test_semantic_template_is_dropped():
    html = page(f"""
      <header><a href="/">Logo</a><nav><ul>{MENU}</ul></nav></header>
      <div class="cookie-banner">We use cookies to improve your experience. Accept all cookies or manage settings.</div>
      <main><h1>Web design</h1><p>{LOREM * 2}</p>
        <aside>Related posts you might like: one two three four five six</aside></main>
      <footer><p>Copyright 2026 Studio. All rights reserved. Privacy. Terms. Contact us today.</p></footer>""")
    n = words(html)
    assert 60 <= n <= 70, n  # h1 + two copies of the paragraph, nothing else
    total = parse_html(html, "https://x.example/", "x.example")
    assert total["facts"]["main_words"] == n and total["word_count"] > n + 40


def test_div_soup_menu_and_classes():
    html = page(f"""
      <div class="site-header"><div class="menu">{MENU}</div></div>
      <div id="content"><h1>About</h1><p>{LOREM}</p></div>
      <div class="links">{"".join(f'<a href="/x{i}">Footer link number {i}</a> ' for i in range(10))}</div>
      <div class="site-footer">Address line one, city, country. Phone number here.</div>""")
    assert 30 <= words(html) <= 36  # the link farm and footer go; the content stays


def test_listing_page_keeps_all_articles_and_header_h1_kept():
    cards = "".join(f"<article><h2>Post {i}</h2><p>{LOREM}</p></article>" for i in range(3))
    html = page(f"<header><h1>Blog</h1></header>{cards}")
    assert words(html) >= 3 * 30 + 1  # listing: body is the root, and the header with the h1 stays


def test_content_wrapper_with_boilerplate_class_survives():
    html = page(f'<main><div class="post has-share-buttons"><p>{LOREM * 3}</p></div>'
                f'<div class="share">Share on X Share on LinkedIn</div></main>')
    assert words(html) == len((LOREM * 3).split())


def test_simhash_near_duplicates():
    rnd = random.Random(1)
    vocab = [f"w{i}" for i in range(400)]
    base = [rnd.choice(vocab) for _ in range(400)]
    near = list(base)
    near[200] = "changed"  # a city name swapped on a location page
    other = [rnd.choice(vocab) for _ in range(400)]
    a, b, c = (content.simhash(" ".join(x)) for x in (base, near, other))
    assert content.simhash("too short to compare") is None
    assert (a ^ b).bit_count() <= 3 and (a ^ c).bit_count() > 10
    dup = content.near_duplicates({"/a": a, "/b": b, "/c": c})
    assert dup == {"/a": ["/b"], "/b": ["/a"]}
