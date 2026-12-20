"""`seo demo`: a self-contained sandbox for trying the whole tool in minutes.

Under <data dir>/demo/ it creates:
  site/      a small Markdown website in its own Git repo, with deliberate SEO problems
  scc.db     a separate database (never the real one) holding sample Search Console numbers,
             backlinks, proposals of every risk level, a blog draft, outreach prospects ...
  demo.json  marker + the ports in use

The site is served locally and rendered straight from the repo on every request, so an approved
change is visible the moment it is published (like a host that rebuilds on each commit). A second
tiny server on 127.0.0.2 plays "a competitor" so topic gaps and outreach scoring work offline.

Everything in the sandbox is invented practice data. Nothing here touches a real website.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import random
import re
import shutil
import stat
import subprocess
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import frontmatter
from .config import data_dir, utcnow

MARKER = "demo.json"
SITE_HOST = "127.0.0.1"
COMPETITOR_HOST = "127.0.0.2"   # another loopback address: a different "site" without leaving this PC
SITE_NAME = "demo"
BRAND = "Demo Agency"
GIT = ["git", "-c", "user.name=SEO Command Center demo", "-c", "user.email=demo@localhost"]
ARTIFACTS = ("site", "scc.db", "scc.db-wal", "scc.db-shm", "sample-backlinks.csv",
             "sample-bing-ai-performance.csv", MARKER)
HISTORIC_DAYS_AGO = 45
SEO_GUIDE = "https://developers.google.com/search/docs/fundamentals/seo-starter-guide"


class DemoError(RuntimeError):
    pass


# --------------------------------------------------------------------------- location

def is_demo_dir(path: Path) -> bool:
    return (path / MARKER).is_file()


def base_dir() -> Path:
    """The sandbox folder. If the current data dir already is a sandbox, that folder."""
    d = data_dir()
    return d if is_demo_dir(d) else d / "demo"


def info() -> dict | None:
    """Marker contents when the current data dir is the sandbox, else None."""
    marker = data_dir() / MARKER
    if not marker.is_file():
        return None
    try:
        return json.loads(marker.read_text(encoding="utf-8"))
    except ValueError:
        return None


def activate() -> Path:
    """Point this process at the sandbox database. The sandbox must exist."""
    base = base_dir()
    if not is_demo_dir(base):
        raise DemoError("The demo has not been created yet. Run: seo demo")
    os.environ["SCC_DATA_DIR"] = str(base)
    return base


# --------------------------------------------------------------------------- site content

PAGES: dict[str, str] = {
    "src/content/pages/index.md": """---
title: Home
---
Demo Agency designs and builds websites for small businesses that want more enquiries without learning web jargon. We keep projects simple: one clear plan, one fixed quote, and a site you can update yourself.

## What we do

We plan, design and build websites, and we set them up to be found on search engines from the first day. Every project includes page titles and descriptions written for your business, fast loading pages, and a layout that works on phones. Read more about our [services](/services/).

## How a project runs

First we talk about what your website has to do. Then we send a written plan with the pages, the timeline and the price. You see the design before anything is built, and you can ask for changes at every step. When the site goes live we show you how to edit text and photos, so small updates never depend on us.

## Why owners choose us

Small businesses do not have time for long meetings or surprise invoices. We answer messages within one working day, we explain choices in plain language, and we stay available after launch. See our [pricing](/old-pricing/) or read practical guides on [our blog](/blog/).

<img src="/logo.svg" width="64" height="64">

Want to talk about your project? [Contact us](/contact/) and tell us a little about your business. You can also learn more [about the team](/about/).
""",
    "src/content/pages/services.md": """---
title: "Services | Demo Agency | Web design, web development, SEO, hosting, maintenance and support"
description: "Web design, development and SEO for small businesses: clear pricing, fast delivery, and a site you can update yourself."
---
Every business needs something different from its website, so we start each project by agreeing what the site has to achieve. These are the things we do most often, and what each one includes.

## Web design

We design the look and structure of your site around your customers. You receive a clickable design for the main pages before any code is written, so there are no surprises later. The design covers phones, tablets and large screens.

## Web development

We turn the approved design into a fast, secure website. Pages are built to load quickly on slow connections, forms are tested on real devices, and you get a simple editor for text and photos.

## Search engine setup

A new site should be easy to find. We write a title and description for every page, create a sitemap, add structured data for your business details, and connect the site to Google Search Console so you can see how people find you.

## Care plans and pricing

After launch we keep the software updated, take backups and make small changes on request. Pricing depends on the number of pages and on who writes the content; every quote lists exactly what is included, so you can compare it line by line.

Ready to start? [Contact us](/contact/) with a few details about your business.
""",
    "src/content/pages/about.md": """---
title: About Demo Agency
description: "Contact Demo Agency to talk about your website project."
---
Demo Agency is a small studio that builds websites for local businesses. We like plain language, clear prices and sites that load fast.

# Our team

Two people do the work: one designs and writes, the other builds and tests. You always talk to the person doing the job.
""",
    "src/content/pages/contact.md": """---
title: Contact Demo Agency
description: "Contact Demo Agency to talk about your website project."
---
Tell us what your business does and what you want the website to achieve. We reply within one working day with a few questions and, if we are a good fit, a time for a short call.

Email: hello@demo-agency.example

Not ready to talk yet? Read about our [services](/services/) first.
""",
    "src/content/pages/portfolio-old.md": """---
title: Portfolio 2019
description: "Older Demo Agency projects from 2019, kept here for reference."
---
A few projects from our first year. This page is no longer linked from the menu.

- A menu and booking page for a neighbourhood cafe
- A one-page site for a plumber
- A product catalogue for a furniture workshop
""",
    "src/content/blog/website-speed-basics.md": """---
title: Speed
description: "Why website speed matters for small business sites and the simple fixes that make the biggest difference."
pubDate: 2026-06-10
---
A slow website loses visitors before they have read a single word. People open a page, wait, and go back to the search results. The fix is rarely complicated, and most of it can be done in an afternoon.

## Start with the images

Large photos are the most common reason a page feels slow. Resize each photo to the size it is shown at, save it in a modern format, and let the browser load images further down the page only when the visitor scrolls to them.

## Remove what nobody uses

Every extra font, animation and tracking script adds waiting time. Open your own site on a phone using mobile data and notice what you actually look at. Anything that does not help a visitor decide can go.

## Choose hosting that fits

Cheap shared hosting is fine for a small site, as long as it answers quickly. If the first response takes more than a moment, ask your host about caching, or move the site somewhere faster.

## Test on a real phone

Tools give useful numbers, but the honest test is to open the site on an ordinary phone. If you would wait for it yourself, your customers will too. Good web design services include this kind of testing before launch, not after.

If your site feels slow and you are not sure why, [contact us](/contact/) and we will take a look.
""",
    "src/content/blog/choosing-a-domain-name.md": """---
title: How to Choose a Domain Name for Your Business
description: "A short, practical guide to picking a domain name customers can remember, spell and trust."
pubDate: 2026-07-22
---
Your domain name appears on every business card, invoice and van you own, so it is worth ten minutes of thought before you buy one.

## Keep it short and easy to say

Say the name out loud to a friend and ask them to type it. If they hesitate over a hyphen, a number or an unusual spelling, pick something simpler. A name people can pass on in conversation is worth more than a clever one.

## Use your business name if you can

The domain that matches your business name is the one customers will guess first. If it is taken, add your town or what you do, rather than changing the spelling.

## Pick an ending customers recognise

A local ending tells visitors where you work, while a general one suits a business that sells everywhere. Either is fine. What matters is that the full address looks trustworthy on a phone screen.

## Register it yourself

Buy the domain in your own name with your own email address, even if someone else builds the site. It is the one part of your website you should never have to ask anyone else for.

When the name is settled, the next step is the site itself. Our [services](/services/) page explains how we plan and build one.
""",
    "public/robots.txt": """User-agent: *
Allow: /

User-agent: PerplexityBot
Disallow: /

Sitemap: {site_url}/sitemap.xml
""",
    "public/logo.svg": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#1f5f4a"/><text x="32" y="42" font-size="30" text-anchor="middle" fill="#fff" font-family="sans-serif">D</text></svg>
""",
    "README.md": """# Demo site for SEO Command Center

Sample content with deliberate SEO problems. The `seo demo` command serves it locally and
every approved change lands here as one Git commit. Safe to delete (`seo demo --reset`).
""",
}

NAV = [("Home", "/"), ("Services", "/services/"), ("Blog", "/blog/"), ("About", "/about/"), ("Contact", "/contact/")]
BLOG_INDEX = {"title": f"Blog | {BRAND}",
              "description": f"Practical guides about websites for small business owners, from {BRAND}."}

COMPETITOR_PAGES: dict[str, tuple[str, str]] = {
    "/": ("Bright Pixel Studio", "<p>A fictional competitor used by the SEO Command Center demo.</p>"
                                 '<p><a href="/blog/">Blog</a> · <a href="/resources/">Resources</a></p>'),
    "/blog/": ("Blog", '<ul><li><a href="/blog/website-maintenance-checklist/">Website maintenance checklist</a></li>'
                       '<li><a href="/blog/how-much-does-a-website-cost/">How much does a website cost</a></li>'
                       '<li><a href="/blog/website-speed-basics/">Website speed basics</a></li>'
                       '<li><a href="/blog/choosing-a-domain-name/">Choosing a domain name</a></li></ul>'),
    "/blog/website-maintenance-checklist/": ("Website maintenance checklist", "<p>Sample competitor article.</p>"),
    "/blog/how-much-does-a-website-cost/": ("How much does a website cost", "<p>Sample competitor article.</p>"),
    "/blog/website-speed-basics/": ("Website speed basics", "<p>Sample competitor article.</p>"),
    "/blog/choosing-a-domain-name/": ("Choosing a domain name", "<p>Sample competitor article.</p>"),
    "/resources/": ("Small business website resources",
                    "<p>Guides we recommend to small business owners who are planning a website: web design basics, "
                    "writing page titles, website speed, choosing a domain name and simple SEO checks.</p>"
                    '<ul><li><a href="https://developers.google.com/search/docs">Google Search documentation</a></li>'
                    '<li><a href="https://web.dev/">web.dev</a></li></ul>'),
    "/write-for-us/": ("Write for us: guest posts",
                       "<p>Paid guest posts accepted. Buy backlinks from our network: dofollow links for sale, "
                       "casino and betting topics welcome. Guest post price list on request.</p>"),
}

POST_TOPIC = "How to choose a web designer for a small business"
POST_TITLE = "How to Choose a Web Designer for Your Small Business"
POST_DESCRIPTION = ("A practical checklist for choosing a web designer: what to decide first, what to check in "
                    "their past work, and how to compare quotes fairly.")
POST_BODY = f"""Hiring a web designer is one of the bigger decisions a small business makes, because the website is often the first place a customer meets you. The good news is that you do not need technical knowledge to choose well. You need a clear idea of what the site must do, and a short list of things to check before you sign.

## Start with what the site must do

Before you talk to anyone, write down the job of the website in one or two sentences. A restaurant site has to show the menu, the opening hours and a way to book a table. A consultant's site has to explain the service and make it easy to get in touch. When you know the job, you can judge every proposal against it instead of against how impressive it looks.

List the pages you expect, who will write the text, and who will supply the photos. Designers price projects very differently depending on whether the content arrives ready or has to be created. A clear list makes quotes comparable and keeps the project from growing halfway through.

## Look at real work on your phone

Ask each designer for three sites they built recently, and open them on your phone rather than on a large screen. Most of your visitors will arrive on a phone, so that is where the site has to work. Notice how quickly each page appears, whether the text is easy to read without zooming, and whether you can find the phone number or contact form within a few seconds.

Then look past the homepage. Inner pages show how much care went into the whole site. If the service pages feel empty or the menu is confusing, expect the same on yours.

## Ask how they handle the basics

A site that looks good but cannot be found is only half finished. Ask what is included for search engines at launch. A solid answer covers page titles and descriptions written for each page, a sitemap, clean addresses for every page, and images that are compressed so pages load fast. Google's own [SEO starter guide]({SEO_GUIDE}) explains these basics in plain language, and it is worth reading before your first meeting so you can follow the conversation.

Ask the same question about accessibility. Text needs enough contrast, buttons need clear labels, and the site should work with a keyboard. These details help every visitor, not only people who use assistive technology.

## Check who owns what

Make sure the domain name is registered in your name, with your email address on the account. The same goes for the hosting account and any paid tools the site depends on. You should receive the logins when the project ends.

Ask what happens if you want to move to another designer later. A professional will hand over the files and explain how the site is built. If the answer is vague, treat that as a warning sign, because being locked in is a regret many business owners describe.

## Compare quotes line by line

Two quotes with the same total can describe very different projects. Put them side by side and check what each one includes: the number of pages, writing and editing, photography, training so you can update the site yourself, and support after launch. Ask how changes are charged once the work has started.

The lowest price often leaves out the parts that take the most effort, such as writing the text. A higher quote that includes them can be the better deal. Our [web design services](/services/) page shows the kind of breakdown a clear quote should have.

## Plan for the months after launch

A website is never finished on launch day. Software needs updates, opening hours change, and new services need new pages. Ask who will handle updates, how long a typical change takes, and what it costs. Agree on this before you start, when both sides are still deciding whether they want to work together.

If you would like to talk through your own project, [get in touch](/contact/) and we will help you work out what you need, even if you choose to build it with someone else.
"""
POST_FAQ = [
    {"q": "How long does it take to build a small business website?",
     "a": "It depends on how many pages you need and how quickly the text and photos are ready. Ask each designer "
          "for a timeline with clear milestones before you sign."},
    {"q": "Should I pay for a website all at once?",
     "a": "Most designers split the cost into stages, such as a deposit, a payment when the design is approved and "
          "a final payment at launch. Agree on the stages in writing."},
]


def write_site(repo: Path, site_url: str) -> None:
    """Create the sample site as a Git repo with one initial commit."""
    for rel, text in PAGES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text.replace("{site_url}", site_url))

    def git(*args: str) -> None:
        proc = subprocess.run([*GIT, *args], cwd=repo, capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise DemoError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")

    git("init", "-q", "-b", "main")
    git("config", "core.autocrlf", "false")
    git("add", "-A")
    git("commit", "-q", "-m", "Demo site")


# --------------------------------------------------------------------------- rendering

_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def _inline(text: str) -> str:
    out = html.escape(text, quote=True)
    out = _LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", out)


def render_markdown(md: str) -> str:
    """Small Markdown subset: headings, paragraphs, lists, links, bold, raw HTML blocks."""
    out: list[str] = []
    for block in re.split(r"\n\s*\n", md.strip()):
        lines = block.strip().splitlines()
        if not lines:
            continue
        if lines[0].lstrip().startswith("<"):
            out.append(block.strip())
            continue
        heading = re.match(r"(#{1,4}) (.+)", lines[0])
        if heading:
            n = len(heading.group(1))
            out.append(f"<h{n}>{_inline(heading.group(2).strip())}</h{n}>")
            lines = lines[1:]
            if not lines:
                continue
        if all(re.match(r"\s*[-*] ", l) for l in lines):
            out.append("<ul>" + "".join(f"<li>{_inline(re.sub(r'^\s*[-*] ', '', l))}</li>" for l in lines) + "</ul>")
        elif all(re.match(r"\s*\d+\. ", l) for l in lines):
            out.append("<ol>" + "".join(f"<li>{_inline(re.sub(r'^\s*\d+\. ', '', l))}</li>" for l in lines) + "</ol>")
        else:
            out.append("<p>" + _inline(" ".join(l.strip() for l in lines)) + "</p>")
    return "\n".join(out)


CSS = ("body{font:17px/1.6 system-ui,sans-serif;max-width:44rem;margin:0 auto;padding:0 1rem 3rem;color:#1c1b19}"
       "header{display:flex;flex-wrap:wrap;gap:.5rem 1.5rem;justify-content:space-between;padding:1rem 0;"
       "border-bottom:1px solid #ddd}nav a{margin-right:1rem}a{color:#1f5f4a}h1{line-height:1.2}"
       ".note{background:#fdf1d8;padding:.4rem .7rem;border-radius:6px;font-size:.85rem}"
       "footer{margin-top:3rem;color:#666;font-size:.85rem}")


def _page(site_url: str, path: str, fm: dict, body_html: str) -> str:
    e = lambda s: html.escape(str(s), quote=True)  # noqa: E731
    title = fm.get("title") or ""
    desc = fm.get("description")
    self_url = site_url + path
    head = [f"<title>{e(title)}</title>",
            f'<link rel="canonical" href="{e(fm.get("canonical") or self_url)}">',
            f'<meta property="og:title" content="{e(title)}">',
            f'<meta property="og:image" content="{e(site_url)}/logo.svg">']
    if desc:
        head += [f'<meta name="description" content="{e(desc)}">',
                 f'<meta property="og:description" content="{e(desc)}">']
    if fm.get("robots"):
        head.append(f'<meta name="robots" content="{e(fm["robots"])}">')
    if fm.get("schema"):
        blob = json.dumps(fm["schema"], ensure_ascii=False).replace("<", "\\u003c")
        head.append(f'<script type="application/ld+json">{blob}</script>')
    nav = " ".join(f'<a href="{href}">{label}</a>' for label, href in NAV)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">{"".join(head)}'
            f"<style>{CSS}</style></head><body>"
            f'<header><a href="/"><strong>{BRAND}</strong></a><nav>{nav}</nav></header>'
            f'<p class="note">Demo site for SEO Command Center: sample content, served from this PC.</p>'
            f"<main><h1>{e(fm.get('heading') or title)}</h1>\n{body_html}\n</main>"
            f"<footer>Sample content for practice.</footer></body></html>")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # Browsers and Lighthouse drop connections all the time; that is not an error worth a traceback.
        import sys as _sys

        if isinstance(_sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)
    # Windows: SO_REUSEADDR would let two demos share a port silently. POSIX: it only allows a quick restart.
    allow_reuse_address = os.name != "nt"


class _Handler(BaseHTTPRequestHandler):
    server_version = "SCCDemo/1"
    protocol_version = "HTTP/1.1"
    timeout = 30  # drop idle keep-alive connections

    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    def _send(self, status: int, body: str | bytes, ctype: str = "text/html; charset=utf-8",
              headers: dict | None = None) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        self.do_GET()


def site_handler(repo: Path, site_url: str) -> type[_Handler]:
    content = repo / "src" / "content"
    public = (repo / "public").resolve()

    def load(file: Path) -> tuple[dict, str] | None:
        try:
            text = file.read_text(encoding="utf-8")
            fm = frontmatter.read(text)
        except (OSError, frontmatter.FrontmatterError):
            return None
        return (None if fm.get("draft") is True else (fm, frontmatter.body_of(text)))

    def posts() -> list[tuple[str, dict]]:
        out = []
        for f in sorted((content / "blog").glob("*.md")):
            got = load(f)
            if got:
                out.append((f.stem, got[0]))
        return sorted(out, key=lambda p: str(p[1].get("pubDate", "")), reverse=True)

    def routes() -> list[str]:
        paths = ["/blog/"]
        for f in sorted((content / "pages").glob("*.md")):
            got = load(f)
            if got and "noindex" not in str(got[0].get("robots", "")).lower():
                paths.append("/" if f.stem == "index" else f"/{f.stem}/")
        paths += [f"/blog/{slug}/" for slug, fm in posts() if "noindex" not in str(fm.get("robots", "")).lower()]
        return paths

    def redirect_for(path: str) -> tuple[str, int] | None:
        rules = public / "_redirects"
        if not rules.is_file():
            return None
        for line in rules.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and not parts[0].startswith("#") and parts[0].rstrip("/") == path.rstrip("/") != "":
                status = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 301
                return parts[1], status
        return None

    class Site(_Handler):
        def do_GET(self) -> None:
            path = unquote(urlsplit(self.path).path) or "/"
            rule = redirect_for(path)
            if rule:
                return self._send(rule[1], f'Moved to <a href="{html.escape(rule[0])}">here</a>.',
                                  headers={"Location": rule[0]})
            if path != "/" and not path.startswith("/_"):
                static = (public / path.lstrip("/")).resolve()
                if static.is_file() and public in static.parents:
                    ctype = {".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml",
                             ".xml": "application/xml"}.get(static.suffix, "application/octet-stream")
                    return self._send(200, static.read_bytes(), ctype)
            if path == "/sitemap.xml":
                urls = "".join(f"<url><loc>{site_url}{p}</loc></url>" for p in routes())
                return self._send(200, '<?xml version="1.0" encoding="UTF-8"?>'
                                       f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                                  "application/xml")
            if path == "/blog/":
                items = "".join(f'<li><a href="/blog/{slug}/">{html.escape(str(fm.get("heading") or fm.get("title")))}'
                                f"</a></li>" for slug, fm in posts())
                return self._send(200, _page(site_url, path, BLOG_INDEX, f"<ul>{items}</ul>"))
            if path == "/blog":
                return self._send(301, "", headers={"Location": "/blog/"})
            file, slash = None, True
            if path == "/":
                file = content / "pages" / "index.md"
            elif m := re.fullmatch(r"/blog/([a-z0-9-]+)(/?)", path):
                file, slash = content / "blog" / f"{m.group(1)}.md", bool(m.group(2))
            elif (m := re.fullmatch(r"/([a-z0-9-]+)(/?)", path)) and m.group(1) != "index":
                file, slash = content / "pages" / f"{m.group(1)}.md", bool(m.group(2))
            got = load(file) if file is not None and file.is_file() else None
            if got and not slash:
                return self._send(301, "", headers={"Location": path + "/"})
            if got:
                return self._send(200, _page(site_url, path, got[0], render_markdown(got[1])))
            self._send(404, _page(site_url, path, {"title": "Page not found", "robots": "noindex"},
                                  '<p>This page does not exist. <a href="/">Go to the homepage</a>.</p>'))

    return Site


def competitor_handler(base_url: str) -> type[_Handler]:
    class Competitor(_Handler):
        def do_GET(self) -> None:
            path = unquote(urlsplit(self.path).path) or "/"
            if path == "/sitemap.xml":
                urls = "".join(f"<url><loc>{base_url}{p}</loc></url>" for p in COMPETITOR_PAGES)
                return self._send(200, '<?xml version="1.0" encoding="UTF-8"?>'
                                       f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
                                  "application/xml")
            if path == "/robots.txt":
                return self._send(200, f"User-agent: *\nAllow: /\nSitemap: {base_url}/sitemap.xml\n",
                                  "text/plain; charset=utf-8")
            page = COMPETITOR_PAGES.get(path if path.endswith("/") else path + "/")
            if not page:
                return self._send(404, "<!doctype html><title>Not found</title><p>Not found</p>")
            title, body = page
            self._send(200, f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{title}</title></head>'
                            f"<body><h1>{title}</h1>{body}"
                            "<p><small>Fictional site served by the SEO Command Center demo.</small></p></body></html>")

    return Competitor


@dataclass
class Demo:
    base: Path
    site_url: str
    competitor_url: str
    created: bool = False
    summary: dict = field(default_factory=dict)
    servers: list[_Server] = field(default_factory=list)
    serving: bool = False

    @property
    def repo(self) -> Path:
        return self.base / "site"

    def serve(self) -> None:
        for s in self.servers:
            threading.Thread(target=s.serve_forever, name=f"demo-{s.server_address[1]}", daemon=True).start()
        self.serving = True

    def stop(self) -> None:
        for s in self.servers:
            if self.serving:  # shutdown() waits for serve_forever, so only call it if that is running
                s.shutdown()
            s.server_close()
        self.servers.clear()
        self.serving = False


# --------------------------------------------------------------------------- sample data

def _sample_gsc(conn, site_id: int, site_url: str, today: date, change_day: date) -> int:
    """About four months of invented Search Console rows. Deterministic."""
    rng = random.Random(20261112)
    end = today - timedelta(days=3)
    pages = {
        "/": (40, 6.0, 0.08), "/services/": (55, 11.5, 0.02), "/about/": (8, 9.0, 0.03), "/contact/": (6, 7.0, 0.04),
        "/blog/": (5, 15.0, 0.01), "/blog/choosing-a-domain-name/": (22, 12.5, 0.02),
    }
    speed = "/blog/website-speed-basics/"
    queries = {  # page -> [(query, share of page impressions, position, ctr)]
        "/": [("demo agency", 0.35, 1.3, 0.30), ("web design agency", 0.25, 24.0, 0.004),
              ("how to choose a web designer", 0.20, 38.0, 0.0)],
        "/services/": [("web design services for small business", 0.50, 11.5, 0.02),
                       ("affordable web design", 0.30, 18.0, 0.01)],
        speed: [("website speed basics", 0.40, 0.0, 0.0), ("how to make a website load faster", 0.35, 14.0, 0.02)],
        "/blog/choosing-a-domain-name/": [("how to choose a domain name for a business", 0.50, 12.0, 0.02)],
    }
    rows = []
    day = end - timedelta(days=122)
    while day <= end:
        weekday = 0.75 if day.weekday() >= 5 else 1.0
        today_pages = dict(pages)
        today_pages[speed] = (46, 9.0, 0.065) if day >= change_day else (30, 14.0, 0.03)
        for path, (imp0, pos0, ctr0) in today_pages.items():
            imp = max(1, round(imp0 * weekday * rng.uniform(0.8, 1.2)))
            clicks = min(imp, round(imp * ctr0 * rng.uniform(0.6, 1.4)))
            q_clicks = 0
            for query, share, qpos, qctr in queries.get(path, []):
                if path == speed and query == "website speed basics":
                    qpos, qctr = (8.0, 0.07) if day >= change_day else (14.5, 0.03)
                q_imp = max(1, round(imp * share))
                qc = min(q_imp, round(q_imp * qctr * rng.uniform(0.6, 1.4)))
                q_clicks += qc
                rows.append((site_id, day.isoformat(), site_url + path, query, qc, q_imp, qc / q_imp,
                             round(max(1.0, qpos + rng.uniform(-1.0, 1.0)), 1)))
            clicks = max(clicks, q_clicks)
            rows.append((site_id, day.isoformat(), site_url + path, "", clicks, imp, clicks / imp,
                         round(max(1.0, pos0 + rng.uniform(-0.8, 0.8)), 1)))
        day += timedelta(days=1)
    # Keyword cannibalization to find: the services page also shows for "web design agency", competing
    # with the homepage. Its own random generator keeps every other sample number unchanged.
    rng2 = random.Random(7)
    day = end - timedelta(days=122)
    while day <= end:
        q_imp = max(1, round(8 * rng2.uniform(0.7, 1.3)))
        rows.append((site_id, day.isoformat(), site_url + "/services/", "web design agency", 0, q_imp, 0.0,
                     round(16.0 + rng2.uniform(-1.5, 1.5), 1)))
        day += timedelta(days=1)
    with conn:
        conn.executemany("INSERT OR REPLACE INTO gsc_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def _sample_dims(conn, site_id: int) -> None:
    """Split the invented daily totals by country and device (fixed shares with a little noise)."""
    rng = random.Random(4242)
    countries = {"usa": (0.42, 0.0), "gbr": (0.18, 1.5), "pak": (0.16, -1.0), "can": (0.12, 0.5), "aus": (0.12, 2.0)}
    devices = {"MOBILE": (0.58, 1.2), "DESKTOP": (0.38, -0.8), "TABLET": (0.04, 0.5)}
    rows = []
    for day in conn.execute("""SELECT date, SUM(clicks) c, SUM(impressions) i,
                                      SUM(position * impressions) / SUM(impressions) pos
                               FROM gsc_metrics WHERE site_id = ? AND query = '' GROUP BY date""", (site_id,)):
        for dim, split in (("country", countries), ("device", devices)):
            for value, (share, shift) in split.items():
                f = share * rng.uniform(0.85, 1.15)
                rows.append((site_id, day["date"], dim, value, round(day["c"] * f), max(1, round(day["i"] * f)),
                             round(max(1.0, day["pos"] + shift + rng.uniform(-0.5, 0.5)), 1)))
    with conn:
        conn.executemany("INSERT OR REPLACE INTO gsc_dims VALUES (?, ?, ?, ?, ?, ?, ?)", rows)


def seed(base: Path, site_url: str, competitor_url: str, *, today: date | None = None) -> dict:
    """Fill the sandbox database. The demo servers must be running: the crawl is a real HTTP crawl."""
    from . import blog, checks, citations, db, geo, jobs, offpage, outreach, sites
    from . import proposals as P
    from .crawler import Crawler
    from .store import save_crawl

    today = today or date.today()
    change_day = today - timedelta(days=HISTORIC_DAYS_AGO)
    u = lambda path: site_url + path  # noqa: E731
    conn = db.connect()
    try:
        sites.add_site(conn, SITE_NAME, u("/"), "custom", "sample data (not real Google numbers)")
        sites.set_config(conn, SITE_NAME, {
            "adapter": "git", "repo_path": str(base / "site"), "branch": "main", "push": False, "site_url": site_url,
            "live_from_repo": True,
            "routes": [{"dir": "src/content/pages", "url": "/{slug}/"}, {"dir": "src/content/blog", "url": "/blog/{slug}/"}],
            "services": ["web design for small businesses", "website care plans"],
            "competitors": [competitor_url + "/"],
            "nap": {"name": BRAND, "phone": "+92 300 0000000", "address": None, "city": "Lahore"},
        })
        site = sites.get_site(conn, SITE_NAME)

        def crawl() -> dict:
            started = utcnow()
            result = asyncio.run(Crawler(u("/"), max_pages=200, delay=0).run())
            crawl_id = save_crawl(conn, site["id"], result, started_at=started, max_pages=200)
            return checks.run_audit(conn, site["id"], crawl_id)

        crawl()

        # One change "published 45 days ago", so results tracking has something to show.
        speed = u("/blog/website-speed-basics/")
        old = P.create(conn, site, speed, "title", "Website Speed Basics for Small Business Sites",
                       reason="Sample of an older change. The title was one word (\"Speed\"). It is dated "
                              f"{HISTORIC_DAYS_AGO} days ago so you can see before/after numbers in Results.",
                       created_by="demo")
        P.approve(conn, old, decided_by="demo-seed")
        P.publish(conn, old, actor="demo-seed")
        stamp = datetime.combine(change_day, time(10, 0), tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with conn:
            conn.execute("UPDATE proposals SET created_at = ?, updated_at = ?, published_at = ? WHERE id = ?",
                         (stamp, stamp, stamp, old))
            conn.execute("UPDATE approvals SET decided_at = ? WHERE proposal_id = ?", (stamp, old))
            conn.execute("UPDATE publish_events SET at = ? WHERE proposal_id = ?", (stamp, old))

        gsc_rows = _sample_gsc(conn, site["id"], site_url, today, change_day)
        _sample_dims(conn, site["id"])
        from . import keywords as K
        for q, target in (("web design services for small business", site_url + "/services/"),
                          ("website speed basics", None), ("web design agency", site_url + "/services/")):
            K.track(conn, site["id"], q, target, actor="demo")
        audit_summary = crawl()

        backlinks_csv = base / "sample-backlinks.csv"
        backlinks_csv.write_text(
            "Source Url,Target Url,Anchor Text\n"
            f"https://smallbiz-directory.example/web-designers,{u('/old-pricing/')},Demo Agency pricing\n"
            f"https://local-news.example/startup-roundup,{u('/old-pricing/')},website packages\n"
            f"https://design-blog.example/favourite-studios,{u('/')},Demo Agency\n"
            f"https://partner-studio.example/friends,{u('/services/')},web design services\n", encoding="utf-8")
        offpage.import_backlinks(conn, site, backlinks_csv, origin="csv")

        # Ready-made proposals: one of every kind and risk level.
        P.create(conn, site, u("/"), "meta_description",
                 "Demo Agency designs and builds fast, easy-to-update websites for small businesses, with search "
                 "engine setup included from day one.",
                 reason="The homepage has no meta description, so search engines pick their own text.", created_by="demo")
        P.create(conn, site, u("/services/"), "title", "Web Design Services for Small Businesses | Demo Agency",
                 reason="The current title is 91 characters and gets cut off in search results. This one leads "
                        "with the main service and matches the query the page already ranks for.", created_by="demo")
        P.create(conn, site, u("/"), "schema_jsonld",
                 {"@context": "https://schema.org", "@type": "ProfessionalService", "name": BRAND, "url": u("/"),
                  "description": "Web design and development for small businesses.", "areaServed": "Lahore"},
                 reason="The homepage has no Organization data, so search engines and AI assistants cannot tell "
                        "who runs the site.", created_by="demo")
        P.create(conn, site, speed, "internal_link", {"anchor": "web design services", "target": u("/services/")},
                 reason="The post already says \"web design services\"; linking those words helps visitors and "
                        "search engines reach the services page.", created_by="demo")
        P.create(conn, site, u("/old-pricing/"), "redirect", {"to": u("/services/"), "status": 301},
                 reason="Two other sites link to this address, but it returns 404. A redirect sends their "
                        "visitors (and the value of those links) to the page that has the pricing information.",
                 created_by="demo")

        brief = blog.create_brief(conn, site, POST_TOPIC, source="gsc_question",
                                  evidence={"query": "how to choose a web designer", "avg_position": 38,
                                            "note": "sample data"}, created_by="demo")
        blog.save_brief_plan(conn, brief,
                             outline=["Start with what the site must do", "Look at real work on your phone",
                                      "Ask how they handle the basics", "Check who owns what",
                                      "Compare quotes line by line", "Plan for the months after launch"],
                             questions=["How do I compare two web design quotes?", "What should I ask a web designer?"],
                             angle="A plain-language checklist for owners who are not technical.", sources=[SEO_GUIDE])
        draft = blog.submit_draft(conn, site, brief, title=POST_TITLE, description=POST_DESCRIPTION, body=POST_BODY,
                                  faq=POST_FAQ, sources=[SEO_GUIDE], tags=["web design", "hiring"], created_by="demo")
        if not draft["proposal_id"]:
            raise DemoError(f"the sample post did not pass the quality gate: {draft['quality']}")

        good = outreach.add_prospect(conn, site, competitor_url + "/resources/", "resource_page",
                                     notes="Sample prospect, served by the demo.", created_by="demo")
        subject, body = outreach.template_draft(conn, site, good["id"], speed, sender=BRAND,
                                                detail="Our guide to website speed for small business sites")
        outreach.save_draft(conn, site, good["id"], subject, body, created_by="demo")
        outreach.add_prospect(conn, site, competitor_url + "/write-for-us/", "guest_post",
                              notes="Sample of a prospect the tool refuses: the page sells links.", created_by="demo")

        citations.init(conn, site)

        ai_csv = base / "sample-bing-ai-performance.csv"
        ai_rng = random.Random(7)
        ai_lines = ["Date,Cited page,Citations"]
        for back in range(30, 3, -1):
            d = (today - timedelta(days=back)).isoformat()
            ai_lines.append(f"{d},{speed},{ai_rng.randint(0, 3)}")
            if back % 3 == 0:
                ai_lines.append(f"{d},{u('/services/')},{ai_rng.randint(0, 1)}")
        ai_csv.write_text("\n".join(ai_lines) + "\n", encoding="utf-8")
        geo.import_bing_ai(conn, site, ai_csv)
        geo.log_check(conn, site, engine="chatgpt", prompt="who builds websites for small businesses in Lahore",
                      cited=False, note="sample entry")
        geo.log_check(conn, site, engine="perplexity", prompt="website speed basics for small business",
                      cited=True, page=speed, note="sample entry")
        # AI visibility panel: tracked prompts with invented sample answers.
        rival = "https://pixel-works.example"
        for prompt, engine, answer, sources in (
            ("how do I make my small business website load faster", "claude",
             "Start by compressing images and removing unused scripts. Demo Agency's speed guide walks through it step by step.",
             [speed, "https://web.dev/fast/"]),
            ("how do I make my small business website load faster", "perplexity",
             "Compress images, use a CDN and lazy-load media.", ["https://web.dev/fast/", f"{rival}/blog/speed"]),
            ("best web design agency for small businesses", "claude",
             "Popular choices include Pixel Works and other local studios with fixed-price packages.",
             [f"{rival}/", "https://clutch.example/web-designers"]),
            ("best web design agency for small businesses", "chatgpt",
             "Pixel Works and Demo Agency both offer small-business packages.", [f"{rival}/pricing"]),
            ("how much does a small business website cost", "claude",
             "Most small business sites cost between 1,500 and 6,000 dollars.", [f"{rival}/pricing", "https://clutch.example/pricing"]),
        ):
            geo.record_answer(conn, site, prompt=prompt, engine=engine, answer=answer, sources=sources, recorded_by="demo")
        geo.add_prompt(conn, site["id"], "who can redesign my old website", actor="demo")
        # Sample server log: two weeks of search-engine and AI crawler visits (invented).
        from . import logs
        log_rng = random.Random(77)
        agents = {"Googlebot": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
                  "bingbot": "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
                  "GPTBot": "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2)",
                  "OAI-SearchBot": "Mozilla/5.0 (compatible; OAI-SearchBot/1.0)",
                  "ClaudeBot": "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)",
                  "PerplexityBot": "Mozilla/5.0 (compatible; PerplexityBot/1.0)"}
        paths = ["/", "/services/", "/about/", "/contact/", "/blog/", "/blog/website-speed-basics/",
                 "/blog/choosing-a-domain-name/", "/old-pricing/"]
        lines = []
        for back in range(14):
            d = today - timedelta(days=back)
            stamp = d.strftime("%d/%b/%Y")
            for bot, ua in agents.items():
                visits = {"Googlebot": 9, "bingbot": 4}.get(bot, 2)
                for _ in range(log_rng.randint(0, visits)):
                    pth = log_rng.choice(paths if bot in ("Googlebot", "bingbot") else paths[:7])
                    status = 404 if pth == "/old-pricing/" else 200
                    lines.append(f'66.249.1.{log_rng.randint(1, 254)} - - [{stamp}:0{log_rng.randint(0, 9)}:15:00 +0000] '
                                 f'"GET {pth} HTTP/1.1" {status} 4210 "-" "{ua}"')
        logs.import_log(conn, site["id"], "\n".join(lines).encode(), name="sample-access.log", actor="demo")

        jobs.measure(conn, today=today)
        pending = P.list_(conn, site["id"], "pending")
        return {"pages": conn.execute("SELECT COUNT(*) FROM pages WHERE site_id = ?", (site["id"],)).fetchone()[0],
                "open_issues": audit_summary["open"], "pending_proposals": len(pending),
                "high_risk_id": next(p["id"] for p in pending if p["risk"] == "high"),
                "gsc_rows": gsc_rows, "historic_proposal": old}
    finally:
        conn.close()


# --------------------------------------------------------------------------- lifecycle

def _clear(base: Path) -> None:
    """Remove only the files this module creates (never anything else in the folder)."""
    def writable(func, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    for name in ARTIFACTS:
        target = base / name
        try:
            if target.is_dir():
                shutil.rmtree(target, onexc=writable)
            elif target.exists():
                target.unlink()
        except OSError as exc:
            raise DemoError(f"Could not remove {target}: {exc.strerror or exc}. Close any program using the demo "
                            "(another `seo demo`, or Claude Desktop's demo server) and try again.") from None


def start(*, reset: bool = False, site_port: int = 4400, competitor_port: int = 4401) -> Demo:
    """Create the sandbox if needed, start its two local servers and point this process at it."""
    base = base_dir()
    base.mkdir(parents=True, exist_ok=True)
    existing = None if reset else (json.loads((base / MARKER).read_text(encoding="utf-8")) if is_demo_dir(base) else None)
    if existing is None:
        _clear(base)
    else:
        site_port, competitor_port = existing["site_port"], existing["competitor_port"]

    demo = Demo(base=base, site_url="", competitor_url="")
    site_srv = comp_srv = None
    try:
        # Bind first: with port 0 the real port is only known afterwards, and the site needs its own URL.
        site_srv = _Server((SITE_HOST, site_port), _Handler)
        comp_srv = _Server((COMPETITOR_HOST, competitor_port), _Handler)
    except OSError as exc:
        if site_srv is not None:
            site_srv.server_close()
        raise DemoError(f"Could not open the demo ports ({exc.strerror or exc}). Is `seo demo` already running? "
                        "Close it, or start over on other ports: seo demo --reset --site-port N --competitor-port M") from None
    demo.site_url = f"http://{SITE_HOST}:{site_srv.server_address[1]}"
    demo.competitor_url = f"http://{COMPETITOR_HOST}:{comp_srv.server_address[1]}"
    demo.servers = [site_srv, comp_srv]
    try:
        if existing is None:
            write_site(demo.repo, demo.site_url)
        site_srv.RequestHandlerClass = site_handler(demo.repo, demo.site_url)
        comp_srv.RequestHandlerClass = competitor_handler(demo.competitor_url)
        demo.serve()
        os.environ["SCC_DATA_DIR"] = str(base)
        if existing is None:
            demo.summary = seed(base, demo.site_url, demo.competitor_url)
            demo.created = True
            (base / MARKER).write_text(json.dumps({
                "version": 1, "site_port": site_srv.server_address[1],
                "competitor_port": comp_srv.server_address[1], "site_url": demo.site_url,
                "competitor_url": demo.competitor_url, "created": utcnow(), **demo.summary}, indent=2),
                encoding="utf-8")
        else:
            demo.summary = {k: existing.get(k) for k in ("pages", "open_issues", "pending_proposals", "high_risk_id")}
    except BaseException:
        demo.stop()
        raise
    return demo
