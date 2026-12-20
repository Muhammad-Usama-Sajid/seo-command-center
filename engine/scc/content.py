"""Main-content extraction and near-duplicate fingerprints.

Word counts over the whole <body> include menus, cookie banners, sidebars and
footers, so a 120-word article inside a heavy template looks like 600 words and
two different pages on the same template look alike. ``main_text`` keeps only
the page's own content: it prefers <main>/<article>, then drops navigation,
headers, footers, asides and link-heavy blocks. Plain heuristics, no extra
dependency; ``simhash`` fingerprints that text for near-duplicate detection.
"""
from __future__ import annotations

import hashlib
import re

from bs4 import BeautifulSoup, Tag

DROP_TAGS = ("nav", "aside", "form", "dialog", "button", "select", "iframe")
DROP_ROLES = {"navigation", "banner", "contentinfo", "complementary", "search", "dialog", "alertdialog", "menu", "menubar"}
# Clutter that is never the page's own content, wherever it sits.
CLUTTER = re.compile(
    r"(^|[-_ ])(breadcrumbs?|cookies?|consent|gdpr|share|sharing|social|related|newsletter|subscribe|popup|modal|"
    r"skip|pagination|comments?)($|[-_ ])", re.I)
# Layout names: page chrome when the page has no <main>/<article>, but inside a
# marked-up main area sites use them for real content blocks (python.org's
# homepage is "widgets" and "menu" lists of its news and events).
LAYOUT = re.compile(r"(^|[-_ ])(nav|navbar|navigation|menu|footer|header|sidebar|masthead|topbar|toolbar|widget)($|[-_ ])", re.I)
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?", re.U)


def _words(el: Tag) -> int:
    return len(el.get_text(" ").split())


def _link_words(el: Tag) -> int:
    return sum(len(a.get_text(" ").split()) for a in el.find_all("a"))


def _boilerplate_attr(el: Tag, semantic: bool) -> bool:
    attrs = el.attrs or {}
    if (attrs.get("role") or "").lower() in DROP_ROLES:
        return True
    if attrs.get("aria-hidden") == "true" or "hidden" in attrs:
        return True
    cls = attrs.get("class") or []
    names = " ".join([attrs.get("id") or "", *(cls.split() if isinstance(cls, str) else cls)])
    return bool(CLUTTER.search(names) or (not semantic and LAYOUT.search(names)))


def _root(soup: BeautifulSoup) -> tuple[Tag, bool]:
    """The element holding the page's content, and whether the page marked it up itself."""
    main = soup.find("main") or soup.find(attrs={"role": "main"})
    if isinstance(main, Tag) and _words(main) >= 5:
        return main, True
    articles = [a for a in soup.find_all("article") if _words(a) >= 5]
    if articles:
        # Several <article>s usually means a listing (blog index); the biggest one
        # is the page's subject only when it clearly dominates.
        biggest = max(articles, key=_words)
        if len(articles) == 1 or _words(biggest) >= 0.6 * sum(_words(a) for a in articles):
            return biggest, True
    return soup.body or soup, False


def main_text(soup: BeautifulSoup) -> str:
    """The page's own text. Mutates ``soup``: call it last, on a soup you no longer need."""
    for tag in soup(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()
    root, semantic = _root(soup)
    total = max(1, _words(root))
    for tag in root.find_all(DROP_TAGS):
        tag.decompose()
    # <header>/<footer> are page chrome, except a post's own header: one with the
    # page's h1, one inside an <article>, or a titled one inside the marked-up main area.
    for tag in root.find_all(["header", "footer"]):
        if getattr(tag, "decomposed", False) or tag.parent is None:
            continue
        if not (tag.find("h1") or tag.find_parent("article") or (semantic and tag.find(["h2", "h3"]))):
            tag.decompose()
    for el in list(root.find_all(True)):
        if getattr(el, "decomposed", False) or el.parent is None:
            continue
        if _boilerplate_attr(el, semantic) and _words(el) < 0.6 * total:
            el.decompose()
    if semantic:  # inside a marked-up main area, link lists are content (blog indexes, resource lists)
        return " ".join(root.get_text(" ").split())
    # Link farms without semantic markup (menus built from <div>/<ul>).
    for el in list(root.find_all(["ul", "ol", "div", "section", "table", "p"])):
        if getattr(el, "decomposed", False) or el.parent is None:
            continue
        w = _words(el)
        if 8 <= w < 0.6 * total and _link_words(el) >= 0.7 * w:
            el.decompose()
    return " ".join(root.get_text(" ").split())


def _syllables(word: str) -> int:
    """Syllables by vowel groups, minus the common silent endings (estimat-es, engag-e-ment, us-ed)."""
    w = word.lower()
    n = len(re.findall(r"[aeiouy]+", w))
    if re.search(r"[^aeiouy]e$", w) and not re.search(r"[^aeiouy]le$", w):
        n -= 1                                           # make, estimate (but: table, people)
    elif re.search(r"[^aeiouy]es$", w) and not re.search(r"(s|x|z|ch|sh|c|g)es$", w):
        n -= 1                                           # estimates, makes (but: boxes, places)
    elif re.search(r"[^aeiouytd]ed$", w):
        n -= 1                                           # used, filtered (but: started, needed)
    n -= len(re.findall(r"[aeiouy][^aeiouy]ement", w))   # engagement, requirement (not implement)
    return max(1, n)


def reading_grade(paragraphs: list[str], min_words: int = 150) -> dict | None:
    """Flesch-Kincaid grade of English running text (school years needed to follow it easily). Each paragraph
    ends a sentence, so headings or list items without full stops cannot merge into one giant sentence.
    None when there is too little text to judge."""
    sentences = [s for p in paragraphs for s in re.split(r"(?<=[.!?])\s+", p.strip()) if re.search(r"[A-Za-z]", s)]
    words = [w for s in sentences for w in re.findall(r"[A-Za-z]+(?:'[a-z]+)?", s)]
    if len(words) < min_words or not sentences:
        return None
    syl = sum(_syllables(w) for w in words)
    grade = 0.39 * len(words) / len(sentences) + 11.8 * syl / len(words) - 15.59
    return {"grade": round(grade, 1), "words": len(words), "words_per_sentence": round(len(words) / len(sentences), 1)}


def simhash(text: str, n: int = 3) -> int | None:
    """64-bit SimHash over word n-grams; None when the text is too short to compare."""
    words = [w.lower() for w in WORD.findall(text)]
    if len(words) < n + 20:
        return None
    acc = [0] * 64
    for i in range(len(words) - n + 1):
        h = int.from_bytes(hashlib.blake2b(" ".join(words[i:i + n]).encode(), digest_size=8).digest(), "big")
        for b in range(64):
            acc[b] += 1 if h >> b & 1 else -1
    return sum(1 << b for b in range(64) if acc[b] > 0)


def near_duplicates(prints: dict[str, int], max_bits: int = 3) -> dict[str, list[str]]:
    """URL -> other URLs whose fingerprint differs in at most ``max_bits`` bits.

    With max_bits=3, two close fingerprints share at least one of four 16-bit
    bands exactly (pigeonhole), so only URLs in a shared band are compared.
    """
    if max_bits > 3:
        raise ValueError("banding is exact only up to 3 differing bits")
    bands: dict[tuple[int, int], list[str]] = {}
    for url, h in prints.items():
        for b in range(4):
            bands.setdefault((b, h >> (16 * b) & 0xFFFF), []).append(url)
    out: dict[str, set[str]] = {}
    for urls in bands.values():
        if len(urls) < 2 or len(urls) > 500:  # a 500-page bucket is a template, not content
            continue
        for i, a in enumerate(urls):
            for b in urls[i + 1:]:
                if (prints[a] ^ prints[b]).bit_count() <= max_bits:
                    out.setdefault(a, set()).add(b)
                    out.setdefault(b, set()).add(a)
    return {u: sorted(v) for u, v in out.items()}


# --------------------------------------------------------------------------- spelling and profanity
# Cheap and dependency-free: no dictionary, so only two kinds of slip are caught. A letter typed three times
# ("Apppointment") and a short list of words people often misspell.
REPEAT3 = re.compile(r"([^\W\d_])\1\1", re.U)
INTERJECTION = re.compile(r"^(?:h+m+|a+h+|o+h+|s+h+|b+r+|g+r+|u+g+h+|m+|z+|x+|w+|e+|o+|y+a+y+|w+o+w+|w+h+e+e+|a+r+g+h+|"
                          r"o+o+p+s+|y+e+s+|n+o+|s+o+|w+h+o+a+|a+w+|e+e+k+|y+u+m+|h+a+(?:h+a+)*|l+o+l+|o+m+g+)$")
MISSPELLINGS = {
    "recieve", "recieved", "reciept", "seperate", "seperately", "definately", "definatly", "occured", "occuring",
    "occurence", "accomodate", "accomodation", "untill", "wich", "goverment", "enviroment", "beleive", "acheive",
    "begining", "calender", "commited", "concious", "existance", "foward", "freind", "garantee", "independant",
    "maintainance", "neccessary", "necesary", "noticable", "occassion", "persue", "posession", "prefered", "publically",
    "recomend", "reccomend", "refered", "relevent", "responsability", "succesful", "sucessful", "tommorow", "truely",
    "wierd", "alot", "accross", "arguement", "buisness", "bussiness", "collegue", "comming", "completly", "excercise",
    "familar", "finaly", "greatful", "harrass", "immediatly", "knowlege", "lenght", "libary", "millenium", "oppurtunity",
    "peice", "posible", "realy", "similiar", "sucess", "suprise", "threshhold", "tounge", "usefull", "writting",
    "experiance", "appointmnet", "apointment", "proffesional", "profesional", "quaility", "tailered", "garentee",
    "availible", "avaliable", "adress", "wether", "thier", "becuase", "beacuse", "pleasent", "custumer",
}
PROFANITY = re.compile(
    r"\b(?:f(?:u|[*#@%!_$])(?:c|[*#@%!_$])k(?:ing|ed|er|ers|in|s)?|f[*#@%!_$]{2,3}k?(?:ing|er|ers)?|motherf[\w*#@%!_$]*|"
    r"sh(?:i|[*#@%!_$])t(?:s|ty|ting|head)?|bullshit|bitch(?:es|y)?|b[*#@%!_$]tch(?:es)?|cunts?|assholes?|a[*#@%!_$]{2}hole)"
    r"(?![\w*#@%!$])", re.I)


def _context(text: str, start: int, end: int, width: int = 40) -> str:
    a, b = max(0, start - width), min(len(text), end + width)
    return ("…" if a else "") + text[a:b].strip() + ("…" if b < len(text) else "")


def writing_problems(text: str) -> dict:
    """Likely typos and swear words in a page's own text (from ``main_text``). Each with the words around it."""
    typos: list[dict] = []
    seen: set[str] = set()
    for m in re.finditer(r"\S+", text):
        token = m.group(0)
        if any(c in token for c in "/@=<>{}\\") or "www" in token.lower() or any(c.isdigit() for c in token):
            continue
        word = token.strip(".,;:!?\"'“”‘’()[]…*-–—")
        if not word or "." in word or not word.replace("-", "").replace("'", "").replace("’", "").isalpha():
            continue
        low = word.lower()
        if re.fullmatch(r"[ivxlcdm]+(-[ivxlcdm]+)?", low):  # Roman numerals and page ranges ("i-xxxix")
            continue
        odd = (REPEAT3.search(word) and not word.isupper() and len(set(low)) > 1
               and not any(INTERJECTION.match(p) for p in re.split(r"[-'’]", low))
               # a name or code with capitals inside ("SuperscriptIII", "iPhone") and Roman numerals or their
               # look-alikes ("betaIII", "betalll" in science texts) are not typing slips
               and not any(c.isupper() for c in word[1:])
               and not re.search(r"(iii|lll)$", low))
        if (odd or low in MISSPELLINGS) and low not in seen:
            seen.add(low)
            typos.append({"word": word, "context": _context(text, m.start(), m.end())})
            if len(typos) >= 10:
                break
    swears: list[dict] = []
    for m in PROFANITY.finditer(text):
        swears.append({"word": m.group(0), "context": _context(text, m.start(), m.end())})
        if len(swears) >= 10:
            break
    return {"typos": typos, "profanity": swears}
