"""Draft style checks: AI filler, leaked notes, rhythm, readability, FAQ shape."""

from scc import blog

HUMAN = """We rebuilt a bakery's website last spring. Their old homepage took nine seconds to load on a phone.

Most of that was one photo. It was 6 MB, straight from the camera. We resized it and the page loaded in under two seconds.

Orders through the site went up the next month. The owner thinks the faster page helped, and so do we, but a new menu launched the same week.

Here is what we check first on any small business site, in the order we check it."""

AI = """In today's fast-paced digital world, a website is essential. When it comes to design, it's worth noting that speed matters.

Websites need speed because visitors leave slow pages quickly and never come back to them again later.

Websites need structure because visitors leave messy pages quickly and never come back to them again later.

Websites need clarity because visitors leave confusing pages quickly and never come back to them again later.

Let's dive into the details and unlock the power of great design. At the end of the day, design is a game-changer."""


def test_human_text_passes_clean():
    assert blog.writing_checks(HUMAN, []) == []


def test_ai_text_is_flagged():
    w = " | ".join(blog.writing_checks(AI, []))
    assert "stock AI phrase" in w and "start with \u201cwebsites\u201d" in w


def test_leaks_and_faq():
    w = blog.writing_checks("Use the target keyword in the intro.\n\n## What does a website cost?\n\nIt depends.",
                            [{"q": "What does a website cost?", "a": "It depends."}, {"q": "Do you host?", "a": "Yes."}])
    joined = " | ".join(w)
    assert "target keyword" in joined and "FAQ repeats a section heading" in joined and "40-80 words" in joined


def test_long_sentences_and_monotone():
    long = "This sentence " + "keeps going and going " * 12 + "until it ends."
    assert any("over 40 words" in x for x in blog.writing_checks(long + "\n\nShort one here.", []))
    even = " ".join(f"Sentence number {i} has exactly seven words." for i in range(20))
    assert any("even rhythm" in x for x in blog.writing_checks(even, []))
