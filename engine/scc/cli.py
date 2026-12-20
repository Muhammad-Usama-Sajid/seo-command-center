"""`seo` command line. Thin layer: every command calls into the engine modules."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import __version__, checks, db, gsc, report, sites, vault
from .config import db_path, utcnow
from .crawler import crawl as run_crawl
from .store import save_crawl

app = typer.Typer(help="SEO Command Center: crawl, Search Console sync, approval-gated SEO.",
                  no_args_is_help=True, add_completion=False)
site_app = typer.Typer(help="Manage the sites this tool looks after.", no_args_is_help=True)
gsc_app = typer.Typer(help="Google Search Console (read-only).", no_args_is_help=True)
app.add_typer(site_app, name="site")
app.add_typer(gsc_app, name="gsc")

console = Console()
err = Console(stderr=True)


def _table(*columns: str) -> Table:
    """A table whose long cells wrap instead of being cut off: URLs must stay readable."""
    table = Table(*columns)
    for col in table.columns:
        col.overflow = "fold"
    return table


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


def _fail(msg: str) -> None:
    err.print(f"[red]Error:[/red] {msg}")
    raise typer.Exit(1)


def _site(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    try:
        return sites.get_site(conn, name)
    except sites.SiteNotFound:
        _fail(f"No site named {name!r}. See: seo site list")


@app.callback()
def _global_options(
    ctx: typer.Context,
    use_demo: Annotated[bool, typer.Option(
        "--demo", help="Work on the practice sandbox instead of your real data (create it with: seo demo).")] = False,
) -> None:
    # No docstring on purpose: Typer would show it instead of the app's help text.
    if use_demo and ctx.invoked_subcommand != "demo":
        from . import demo

        try:
            demo.activate()
        except demo.DemoError as exc:
            _fail(str(exc))


def _serve_dashboard(port: int, open_browser: bool) -> None:
    """Run the local dashboard until Ctrl+C."""
    import secrets
    import socket
    import webbrowser

    import uvicorn

    from .api import create_app

    def free(p: int) -> bool:
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", p)) != 0

    if port == 0 or not free(port):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
    token = secrets.token_urlsafe(32)
    url = f"http://127.0.0.1:{port}/#token={token}"
    console.print(f"Dashboard: {url}", highlight=False, soft_wrap=True)
    console.print("[dim]The link contains a one-time secret for this session; don't share it. Ctrl+C to stop.[/dim]")
    if open_browser:
        webbrowser.open(url)
    uvicorn.run(create_app(token), host="127.0.0.1", port=port, log_level="warning")


@app.command("demo")
def demo_cmd(
    reset: Annotated[bool, typer.Option(help="Throw the sandbox away and build a fresh one.")] = False,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Open the dashboard in a browser.")] = True,
    port: Annotated[int, typer.Option(help="Dashboard port (0 = pick a free one).")] = 8766,
    site_port: Annotated[int, typer.Option(help="Port of the sample site (used when the sandbox is created).")] = 4400,
    competitor_port: Annotated[int, typer.Option(help="Port of the sample competitor site.")] = 4401,
    setup_only: Annotated[bool, typer.Option(help="Create the sandbox and exit without starting the dashboard.")] = False,
) -> None:
    """Practice sandbox: a sample website with SEO problems, sample data and ready-made proposals."""
    from . import demo

    try:
        with console.status("Preparing the practice sandbox (first run takes a few seconds) ..."):
            d = demo.start(reset=reset, site_port=site_port, competitor_port=competitor_port)
    except demo.DemoError as exc:
        _fail(str(exc))
    try:
        s = d.summary
        say = lambda text="": console.print(text, highlight=False, soft_wrap=True)  # noqa: E731
        say(f"{'Created' if d.created else 'Opened'} the practice sandbox: {s.get('pages')} pages, "
            f"{s.get('open_issues')} SEO issues, {s.get('pending_proposals')} changes waiting for approval.")
        say(f"Sample site:  {d.site_url}/   (invented content, served from this PC)")
        say(f"Folder:       {d.base}")
        if setup_only:
            return
        say()
        say("[bold]Try this (about 5 minutes)[/bold]")
        say(f"  1. Approvals: on the \"Title tag\" card open the page link ({d.site_url}/services/) and look "
            "at the browser tab title. Click Approve & publish, then reload that page: the title has changed.")
        say(f"  2. On the red \"Redirect\" card type APPROVE {s.get('high_risk_id')} and publish. "
            f"Then open {d.site_url}/old-pricing/ : it now lands on the services page.")
        say(f"  3. Approve & publish the blog post, then open {d.site_url}/blog/ .")
        say("  4. Site audit: click \"Crawl now\" and watch the problem count and health score change.")
        say("  5. Page speed: click \"Run test\" (about 20 seconds a page) to measure real loading speed.")
        say("  6. History: roll any change back and reload the page.")
        say("In a second terminal, the same sandbox from the command line:")
        say("  seo --demo results        seo --demo audit demo        seo --demo blog topics demo")
        say("  seo --demo backlinks lost demo        seo --demo outreach list demo        seo --demo geo report demo")
        say("Start over any time with: seo demo --reset")
        say()
        _serve_dashboard(port, open_browser)
    finally:
        d.stop()


# --------------------------------------------------------------------------- general

@app.command()
def status() -> None:
    """Show where data lives and what is connected."""
    with _db() as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        n_sites = conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0]
        conns = conn.execute("SELECT provider, account, keyring_ref, scopes FROM connections").fetchall()
    console.print(f"SEO Command Center engine {__version__}")
    console.print(f"Database: {db_path()} (schema v{version})")
    console.print(f"Sites: {n_sites}")
    if not conns:
        console.print("Connections: none")
    for c in conns:
        present = "secret in keychain" if vault.get(c['keyring_ref']) else "[red]secret missing[/red]"
        console.print(f"Connection: {c['provider']}/{c['account']} ({c['scopes']}) - {present}")


# --------------------------------------------------------------------------- sites

@site_app.command("add")
def site_add(
    name: Annotated[str, typer.Argument(help="Short name, e.g. 'agency'.")],
    url: Annotated[str, typer.Argument(help="Homepage URL, e.g. https://example.com/")],
    kind: Annotated[str, typer.Option(help="wordpress or custom")] = "custom",
    gsc_property: Annotated[str | None, typer.Option("--gsc", help="sc-domain:example.com or https://example.com/")] = None,
) -> None:
    """Register a site."""
    if kind not in ("wordpress", "custom"):
        _fail("--kind must be 'wordpress' or 'custom'")
    with _db() as conn:
        try:
            site_id = sites.add_site(conn, name, url, kind, gsc_property)
        except ValueError as exc:
            _fail(str(exc))
        except sqlite3.IntegrityError:
            _fail(f"A site named {name!r} already exists.")
    console.print(f"Added site #{site_id} {name!r}. Next: seo crawl {name}")


@site_app.command("list")
def site_list() -> None:
    """List registered sites."""
    with _db() as conn:
        rows = sites.list_sites(conn)
        last = {r["site_id"]: r for r in conn.execute(
            "SELECT site_id, MAX(finished_at) finished_at, pages_crawled FROM crawl_runs "
            "WHERE status = 'done' GROUP BY site_id")}
    if not rows:
        console.print("No sites yet. Add one: seo site add <name> <url> --kind wordpress|custom")
        return
    table = _table("name", "url", "kind", "gsc property", "last crawl")
    for r in rows:
        lc = last.get(r["id"])
        table.add_row(r["name"], r["base_url"], r["kind"], r["gsc_property"] or "-",
                      f"{lc['finished_at']} ({lc['pages_crawled']} pages)" if lc else "never")
    console.print(table)


@site_app.command("remove")
def site_remove(name: str, yes: Annotated[bool, typer.Option("--yes", help="Don't ask.")] = False) -> None:
    """Remove a site and everything stored for it (crawls, issues, proposals, data). Your live website is not touched."""
    with _db() as conn:
        site = _site(conn, name)
        if not yes and not typer.confirm(f"Remove {name} ({site['base_url']}) and all its data from this tool?"):
            raise typer.Exit(1)
        out = sites.remove_site(conn, name)
    console.print(f"Removed {name} ({out['rows']} stored rows). The website itself was not changed.")


@site_app.command("connect-git")
def site_connect_git(
    name: str,
    repo: Annotated[str, typer.Option(help="Local path of the site's Git repository.")],
    branch: Annotated[str, typer.Option(help="Branch the host deploys from.")] = "main",
    push: Annotated[bool, typer.Option(help="Push after each publish/rollback so the host rebuilds.")] = False,
    route: Annotated[list[str] | None, typer.Option(
        help="content_dir=url_pattern, repeatable. Default: the Astro site starter layout.")] = None,
) -> None:
    """Let approved changes publish to a custom site through its Git repo."""
    from pathlib import Path

    from .adapters import AdapterError
    from .adapters.git_repo import GitRepoAdapter

    routes = [{"dir": "src/content/pages", "url": "/{slug}/"}, {"dir": "src/content/blog", "url": "/blog/{slug}/"}]
    if route:
        routes = []
        for r in route:
            if "=" not in r:
                _fail(f"--route must look like src/content/blog=/blog/{{slug}}/, got {r!r}")
            d, u = r.split("=", 1)
            u = u.strip()
            if not u.startswith("/") or "{slug}" not in u or ":" in u:
                _fail(f"URL pattern must be a site path containing {{slug}}, like /blog/{{slug}}/, got {u!r}"
                      " (Git Bash rewrites leading slashes: set MSYS_NO_PATHCONV=1 or use PowerShell)")
            routes.append({"dir": d.strip(), "url": u})
    config = {"adapter": "git", "repo_path": str(Path(repo).resolve()), "branch": branch, "push": push,
              "routes": routes}
    try:
        pages = GitRepoAdapter(config).list_pages()
    except AdapterError as exc:
        _fail(str(exc))
    with _db() as conn:
        _site(conn, name)
        sites.set_config(conn, name, config)
    console.print(f"{name}: publishing via Git repo {config['repo_path']} (branch {branch}, "
                  f"push {'on' if push else 'off'}); {len(pages)} content files found.")
    for p in pages[:10]:
        console.print(f"    {p.url}  <-  {p.source}", highlight=False)


@site_app.command("connect-wordpress")
def site_connect_wordpress(
    name: str,
    username: Annotated[str, typer.Option(help="Dedicated WordPress user with the Editor role.")],
    api_base: Annotated[str | None, typer.Option(help="REST root; default <site url>/wp-json")] = None,
    via: Annotated[str, typer.Option(help="mcp: through the official WordPress MCP Adapter (WordPress 6.9+, "
                                          "connector 0.3.0+); rest: the connector's REST routes.")] = "rest",
) -> None:
    """Let approved changes publish to a WordPress site (needs the Connector plugin)."""
    if via not in ("mcp", "rest"):
        _fail("--via must be 'mcp' or 'rest'")
    with _db() as conn:
        site = _site(conn, name)
    api = (api_base or site["base_url"].rstrip("/") + "/wp-json").rstrip("/")
    from urllib.parse import urlsplit as _us

    if _us(api).scheme != "https" and (_us(api).hostname or "") not in ("localhost", "127.0.0.1", "::1"):
        _fail(f"{api} is not https: the application password would travel unencrypted. Turn on HTTPS for "
              "the site first (most hosts offer a free certificate).")
    password = typer.prompt("Application password (Users > Profile > Application Passwords)", hide_input=True)
    from . import setup

    with _db() as conn:
        try:
            info = setup.connect_wordpress(conn, name, username, password, api_base=api, via=via)
        except setup.SetupError as exc:
            _fail(str(exc))
    if info["warning"]:
        console.print(f"[yellow]{info['warning']}[/yellow]")
    console.print(f"{name}: connected to WordPress {info.get('wordpress')} as {info.get('user')} "
                  f"(roles {info['roles']}); SEO fields go to {info.get('seo_backend')}. Password stored in the OS keychain.")
    if info.get("via") == "mcp":
        console.print("Approved changes publish through the WordPress MCP Adapter. The approval key that lets "
                      "only this tool write through MCP is stored in the OS keychain.")


@site_app.command("indexnow")
def site_indexnow(
    name: str,
    enable: Annotated[bool, typer.Option("--enable/--disable", help="Turn IndexNow pings on or off.")] = True,
    static_dir: Annotated[str, typer.Option(help="Git sites: folder served at the site root.")] = "public",
) -> None:
    """Ping IndexNow (Bing, Yandex...) after each publish. Enabling installs the key file on the site."""
    from urllib.parse import urljoin

    from . import adapters, indexnow
    from .adapters import AdapterError

    with _db() as conn:
        site = _site(conn, name)
        cfg = json.loads(site["config"] or "{}")
        current = cfg.get("indexnow") or {}
        if not enable:
            sites.update_config(conn, name, indexnow={**current, "enabled": False} if current else None)
            console.print(f"{name}: IndexNow off.")
            return
        if current.get("key"):
            sites.update_config(conn, name, indexnow={**current, "enabled": True})
            console.print(f"{name}: IndexNow on (key {current['key'][:6]}..., {current['key_location']}).")
            return
        key = indexnow.generate_key()
        try:
            adapter = adapters.for_site(site)
            if cfg.get("adapter") == "git":
                res = adapter.add_static_file(f"{static_dir.strip('/')}/{key}.txt", key + "\n",
                                              message="SEO Command Center: add IndexNow key file")
            elif cfg.get("adapter") == "wordpress":
                res = adapter.set_indexnow_key(key)
            else:
                _fail("IndexNow needs a publishing connection (connect-git or connect-wordpress) to host the key file")
        except AdapterError as exc:
            _fail(str(exc))
        location = urljoin(site["base_url"], f"/{key}.txt")
        sites.update_config(conn, name, indexnow={"enabled": True, "key": key, "key_location": location})
    console.print(f"{name}: IndexNow on. Key file: {res.detail}. It must be live at {location} "
                  "(deploy the site) before pings are accepted.")


@site_app.command("set-gsc")
def site_set_gsc(name: str, gsc_property: str) -> None:
    """Link a site to its Search Console property."""
    with _db() as conn:
        _site(conn, name)
        sites.set_gsc_property(conn, name, gsc_property)
    console.print(f"{name}: GSC property set to {gsc_property}")


# --------------------------------------------------------------------------- crawl

@app.command()
def crawl(
    name: str,
    max_pages: Annotated[int, typer.Option(min=1, help="Stop after this many URLs.")] = 500,
    concurrency: Annotated[int, typer.Option(min=1, max=16)] = 4,
    delay: Annotated[float, typer.Option(min=0, help="Seconds each worker waits between requests.")] = 0.25,
) -> None:
    """Crawl a site (respects robots.txt) and store a snapshot."""
    with _db() as conn:
        site = _site(conn, name)
        from . import launch

        preview = launch.preview_for(site)
        try:
            launch.ensure_preview_running(site, conn)
        except launch.LaunchError as exc:
            _fail(str(exc))
        started = utcnow()
        where = f"{site['base_url']} (from the preview {preview})" if preview else site["base_url"]
        with console.status(f"Crawling {where} ...") as spinner:
            def progress(done: int, queued: int) -> None:
                spinner.update(f"Crawling {where} ... {done}/{queued} URLs")

            result = run_crawl(site["base_url"], max_pages=max_pages, concurrency=concurrency,
                               delay=delay, on_page=progress, preview_url=preview)
        crawl_id = save_crawl(conn, site["id"], result, started_at=started, max_pages=max_pages)
        summary = checks.run_audit(conn, site["id"], crawl_id)
    console.print(f"Crawl #{crawl_id}: {len(result.pages)} URLs fetched, "
                  f"{len(result.sitemap_urls)} in sitemaps, robots.txt: {result.robots_status}")
    if result.robots_blocked:
        console.print(f"Skipped {len(result.robots_blocked)} URLs disallowed by robots.txt")
    if result.truncated:
        console.print(f"[yellow]Stopped at --max-pages {max_pages}; the site has more URLs.[/yellow]")
    console.print(f"Audit: {summary['open']} open issues ({summary['new']} new, "
                  f"{summary['resolved']} resolved since last crawl)")
    console.print(f"Next: seo audit {name}   or   seo report {name}")


# --------------------------------------------------------------------------- prospects

move_app = typer.Typer(help="Move everything to another PC: one zip, then one double-click there.",
                       no_args_is_help=True)
app.add_typer(move_app, name="move")


@move_app.command("pack")
def move_pack_cmd(
    to: Annotated[str | None, typer.Option(help="Folder for the zip (default: your Desktop).")] = None,
    keys: Annotated[bool, typer.Option("--keys/--no-keys", help="Include the saved keys (Google connection file, "
                                       "add-on API keys, WordPress passwords). On by default.")] = True,
) -> None:
    """Make one zip with the code, your sites and reports, and (by default) your saved keys."""
    from pathlib import Path

    from . import move

    with console.status("Packing (about a minute) ..."):
        try:
            out = move.pack(Path(to) if to else None, keys=keys)
        except move.MoveError as exc:
            _fail(str(exc))
    console.print(f"Saved {out['path']} ({out['bytes'] / 1_000_000:.1f} MB): {len(out['sites'])} site(s), "
                  f"{len(out['keys'])} saved key(s).", highlight=False)
    if out["keys"]:
        console.print("[yellow]The zip holds your saved keys: keep it private and delete it once the other PC is "
                      "set up.[/yellow]")
    console.print("On the other PC: unzip it in your user folder, open SEO-Command-Center and double-click "
                  "'Install on this PC'.")


@move_app.command("restore")
def move_restore_cmd(
    folder: str,
    replace: Annotated[bool, typer.Option("--replace", help="Overwrite sites already on this PC (backed up first).")] = False,
) -> None:
    """Put moved data and keys in place (the installer runs this from the _move folder)."""
    from pathlib import Path

    from . import move

    try:
        out = move.restore(Path(folder), replace=replace)
    except move.MoveError as exc:
        _fail(str(exc))
    console.print(f"Restored {len(out['sites'])} site(s) and {len(out['keys'])} saved key(s) into {out['data_dir']}.",
                  highlight=False)
    for line in out["attention"]:
        console.print(f"  [yellow]to do:[/yellow] {line}", highlight=False)


@app.command("design-score")
def design_score_cmd(
    name: str,
    score: Annotated[int | None, typer.Argument(min=0, max=100, help="Your UI/UX design score, 0-100.")] = None,
    note: Annotated[str, typer.Option(help="One line on why (shown in the report).")] = "",
    clear: Annotated[bool, typer.Option("--clear", help="Remove your score; the next design review grades again.")] = False,
    pdf: Annotated[bool, typer.Option("--pdf/--no-pdf", help="Client audits: write the PDF again with it.")] = True,
) -> None:
    """Set the UI/UX design score yourself (it overrides the AI's score sheet until you clear it)."""
    from . import clientaudit, visual

    if score is None and not clear:
        _fail("Give a score (0-100) or --clear.")
    with _db() as conn:
        site = _site(conn, name)
        visual.set_owner_design_score(name, None if clear else score, note)
        console.print("Cleared." if clear else f"Design score for {name}: {score}/100 (yours).")
        if pdf and sites_is_client(site):
            last = clientaudit.run(conn, name, review="none", review_only=True, speed=0)
            console.print(f"PDF: {last.get('pdf_path')}  (overall {last.get('overall')})", highlight=False)


@app.command("area-score")
def area_score_cmd(
    name: str,
    area: Annotated[str, typer.Argument(help="seo, performance, ux, conversion or accessibility")],
    score: Annotated[int | None, typer.Argument(min=0, max=100, help="Your score for that area, 0-100.")] = None,
    note: Annotated[str, typer.Option(help="One line on why (shown in the report).")] = "",
    clear: Annotated[bool, typer.Option("--clear", help="Remove it; the measured score is used again.")] = False,
    pdf: Annotated[bool, typer.Option("--pdf/--no-pdf", help="Client audits: write the PDF again with it.")] = True,
) -> None:
    """Set one area's score yourself (labelled 'set by the auditor' in the report; kept across runs)."""
    from . import clientaudit, sites

    if area not in ("seo", "performance", "ux", "conversion", "accessibility"):
        _fail("area must be seo, performance, ux, conversion or accessibility")
    if score is None and not clear:
        _fail("Give a score (0-100) or --clear.")
    with _db() as conn:
        site = _site(conn, name)
        own = dict(json.loads(site["config"] or "{}").get("auditor_scores") or {})
        if clear:
            own.pop(area, None)
        else:
            own[area] = {"score": score, "note": note.strip()[:300]}
        sites.update_config(conn, name, auditor_scores=own)
        console.print(f"{area}: " + ("measured score again." if clear else f"{score}/100 (yours)."))
        if pdf and sites_is_client(sites.get_site(conn, name)):
            last = clientaudit.run(conn, name, review="none", review_only=True, speed=0)
            console.print(f"PDF: {last.get('pdf_path')}  (overall {last.get('overall')})", highlight=False)


def sites_is_client(site) -> bool:
    from . import sites

    return sites.is_client_audit(site) and bool(json.loads(site["config"] or "{}").get("client_last"))


business_app = typer.Typer(help="Business profile: what a site sells, to whom, where, and what a visitor should do "
                                 "(read by the checks, the design reviews and Claude's marketing skills).")
app.add_typer(business_app, name="business")


@business_app.command("show")
def business_show_cmd(name: str) -> None:
    """Show a site's business profile."""
    from . import business

    with _db() as conn:
        _site(conn, name)
        p = business.get(conn, name)
    for k, v in p["fields"].items():
        console.print(f"{k:12} {v or '-'}", highlight=False)
    console.print("")
    console.print(p["document"] or "(no profile document yet: seo business draft " + name + ")", highlight=False)


@business_app.command("draft")
def business_draft_cmd(name: str,
                       save: Annotated[bool, typer.Option("--save", help="Save it as the profile document.")] = False) -> None:
    """A first profile document from what the website says (gaps marked "to fill in")."""
    from . import business

    with _db() as conn:
        _site(conn, name)
        doc = business.draft(conn, name)
        if save:
            business.save(conn, name, document=doc, actor="cli")
    console.print(doc, highlight=False)
    if save:
        console.print("[green]Saved.[/green] Fill the gaps on the Setup screen or with: seo business set")


@business_app.command("set")
def business_set_cmd(
    name: str,
    kind: Annotated[str | None, typer.Option(help="local_service, booking, shop, saas, agency, publisher, nonprofit, other")] = None,
    main_action: Annotated[str | None, typer.Option(help="book, call, quote, enquire, buy, signup, subscribe, read, donate, visit")] = None,
    one_liner: Annotated[str | None, typer.Option(help="What it offers, in one sentence.")] = None,
    area: Annotated[str | None, typer.Option(help="Where it serves customers.")] = None,
    customers: Annotated[str | None, typer.Option(help="Who buys.")] = None,
    document: Annotated[str | None, typer.Option(help="A markdown file with the whole profile document.")] = None,
) -> None:
    """Change the profile's short fields (only those given), or load the document from a file."""
    from pathlib import Path

    from . import business

    fields = {k: v for k, v in {"kind": kind, "main_action": main_action, "one_liner": one_liner, "area": area,
                                "customers": customers}.items() if v is not None}
    doc = Path(document).read_text(encoding="utf-8") if document else None
    with _db() as conn:
        _site(conn, name)
        try:
            business.save(conn, name, fields=fields, document=doc, actor="cli")
        except business.BusinessError as exc:
            _fail(str(exc))
    console.print("[green]Saved.[/green]")


client_app = typer.Typer(help="Client audits: the full website audit (PDF) for any website, kept apart from "
                                "your own sites.", no_args_is_help=True)
app.add_typer(client_app, name="client")


def _reviewer_text(by: str | None) -> str:
    if not by:
        return "none"
    return "Claude" if by == "claude" else f"local model {by.split(':', 1)[-1]} (free)"


@client_app.command("audit")
def client_audit_cmd(
    address: str,
    pages: Annotated[int, typer.Option(help="Read up to this many pages.")] = 500,
    review: Annotated[str, typer.Option(
        help="Who reviews the design screenshots: local (a model in Ollama on this PC, free), claude (Claude Code: "
             "counts against your Claude plan, or billed per use if ANTHROPIC_API_KEY is set) or none.")] = "local",
    review_only: Annotated[bool, typer.Option(
        "--review-only", help="Keep the last crawl and screenshots; only review the design again (e.g. --review "
                              "claude) and rewrite the audit.")] = False,
    speed: Annotated[int, typer.Option(help="Speed-test this many key pages on a phone (0: none).")] = 3,
    pdf: Annotated[bool, typer.Option("--pdf/--no-pdf", help="Also print the PDF.")] = True,
) -> None:
    """Audit a client's website (or any website) without adding it to your sites; prints where the PDF is."""
    from . import clientaudit, fixer, local_ai

    if review not in clientaudit.REVIEWERS:
        _fail(f"--review must be one of {', '.join(clientaudit.REVIEWERS)}")
    with _db() as conn:
        try:
            found = clientaudit.add(conn, address)
        except clientaudit.ClientAuditError as exc:
            _fail(str(exc))
        if review == "claude" and fixer.claude_path():
            how = ("billed per use (ANTHROPIC_API_KEY is set)" if os.environ.get("ANTHROPIC_API_KEY", "").strip()
                   else "on this PC's Claude login (counts against your Claude plan)")
            console.print(f"Claude Code reviews the design afterwards, {how}. --review local is free.")
        elif review == "local":
            console.print(local_ai.status()["note"], highlight=False)
        with console.status(f"Auditing {found['base_url']} (a few minutes) ...") as spinner:
            try:
                last = clientaudit.run(conn, found["name"], pages=pages, review=review, pdf=pdf,
                                       review_only=review_only, speed=speed, say=lambda m: spinner.update(m))
            except clientaudit.ClientAuditError as exc:
                _fail(str(exc))
    console.print(f"Score {last['overall']} · {last['findings']} findings · {last['pages_read']} pages read")
    if last.get("reviewed_by") or last.get("visual_error"):
        console.print(f"Design review: {_reviewer_text(last.get('reviewed_by'))}"
                      + (f" ({last['visual_error']})" if last.get("visual_error") else ""), highlight=False)
    console.print(f"PDF: {last['pdf_path'] or 'not made (' + str(last['pdf_error']) + ')'}", highlight=False)
    console.print(f"Web page: {last['html_path']}", highlight=False)


@client_app.command("list")
def client_list_cmd() -> None:
    """Your client audits, newest first."""
    from . import clientaudit

    with _db() as conn:
        rows = clientaudit.list_(conn)
    if not rows:
        console.print("No client audits yet: seo client audit <address>")
    for r in rows:
        last = r["last"] or {}
        console.print(f"  {r['name']:24} {r['url']:40} {str(last.get('at') or 'not audited')[:10]}  "
                      f"score {last.get('overall', '-')}", highlight=False)


@client_app.command("delete")
def client_delete_cmd(name: str) -> None:
    """Delete a client audit and everything stored for it (their website is not changed)."""
    from . import clientaudit

    with _db() as conn:
        try:
            clientaudit.delete(conn, name)
        except clientaudit.ClientAuditError as exc:
            _fail(str(exc))
    console.print(f"Deleted the client audit {name}.")


prospect_app = typer.Typer(help="Prospect Snapshot: check a possible client's website, get a report and email drafts.",
                           no_args_is_help=True)
app.add_typer(prospect_app, name="prospect")


@prospect_app.command("check")
def prospect_check(url: str, name: Annotated[str, typer.Option(help="Contact's name.")] = "",
                   city: str = "", speed: Annotated[bool, typer.Option(help="Run a phone speed test (about 30 s).")] = True,
                   pdf: bool = True) -> None:
    """Check a prospect's site: three fixes, a one-page report, and the emails to send yourself."""
    from . import prospect

    with console.status(f"Reading {url} (up to {prospect.MAX_PAGES} pages, politely)..."):
        try:
            snap = prospect.check(url, name=name, city=city, speed_test=speed)
        except prospect.ProspectError as exc:
            _fail(str(exc))
    with _db() as conn:
        saved = prospect.save(conn, snap, pdf=pdf)
    console.print(f"[bold]#{saved['id']} {snap['domain']}[/bold]: {snap['pages_checked']} pages read")
    for s in snap["sections"]:
        console.print(f"  {s['label']:34} {s['status']:11} {s['note']}")
    console.print("\n[bold]Three things to fix first[/bold]")
    for i, t in enumerate(snap["top"], 1):
        console.print(f"  {i}. {t['title']}\n     [dim]{t['check']}[/dim]")
    em = snap["emails"]
    console.print(f"\n[bold]First email[/bold] ({em['first']['words']} words). Subject: {em['first']['subject']}\n")
    console.print(em["first"]["body"], highlight=False)
    for c in em["checks"]:
        console.print(f"[yellow]{c}[/yellow]")
    console.print(f"\n[dim]{em['legal']}[/dim]")
    console.print(f"\nReport: {saved['report_path']}" + (f"\nPDF:    {saved['pdf_path']}" if saved["pdf_path"] else ""))
    console.print(f"After sending: seo prospect status {saved['id']} emailed")


@prospect_app.command("list")
def prospect_list() -> None:
    """Every prospect checked, newest first, with where each lead stands."""
    from . import prospect

    with _db() as conn:
        rows = prospect.list_(conn)
    if not rows:
        console.print("No prospects yet. Start with: seo prospect check <website>")
        return
    t = _table("#", "Site", "Status", "Checked", "First fix")
    for r in rows:
        t.add_row(str(r["id"]), r["domain"], r["status"], r["created_at"][:10], (r["top"] or ["-"])[0])
    console.print(t)


@prospect_app.command("status")
def prospect_status(prospect_id: int, status: str, notes: Annotated[str | None, typer.Option(help="Why (won/lost reasons help later).")] = None) -> None:
    """Move a lead along: new, emailed, replied, call, won, lost."""
    from . import prospect

    with _db() as conn:
        try:
            prospect.set_status(conn, prospect_id, status, notes)
        except prospect.ProspectError as exc:
            _fail(str(exc))
    console.print(f"#{prospect_id}: {status}")


@prospect_app.command("agency")
def prospect_agency(name: str | None = None, sender: str | None = None, email: str | None = None,
                    website: str | None = None, phone: str | None = None, address: str | None = None,
                    services: Annotated[list[str] | None, typer.Option(help="web_design, seo, speed, tracking (repeat).")] = None) -> None:
    """Your agency details for reports and email signatures, and the services you sell."""
    from . import prospect

    try:
        a = prospect.set_agency(name=name, sender=sender, email=email, website=website, phone=phone, address=address,
                                services=services)
    except prospect.ProspectError as exc:
        _fail(str(exc))
    for k, v in a.items():
        console.print(f"{k:9} {', '.join(v) if isinstance(v, list) else v or '-'}")


# --------------------------------------------------------------------------- site watch

@app.command("watch-sites")
def watch_sites() -> None:
    """Check certificates, domain expiry, nameservers and that each homepage answers (also runs nightly)."""
    from . import sitewatch

    with _db() as conn:
        res = sitewatch.run(conn)
    if not res:
        console.print("No live sites to watch (sites in Launch Mode or on this PC are skipped).")
    for name, r in res.items():
        if "error" in r:
            console.print(f"[red]{name}: {r['error']}[/red]")
            continue
        c, d, h = r.get("certificate") or {}, r.get("domain") or {}, r.get("homepage") or {}
        console.print(f"[bold]{name}[/bold]  homepage: {'ok' if h.get('ok') else h.get('error')}"
                      f" | certificate: {c.get('expires', c.get('error', '-'))}"
                      f" | domain {d.get('name')}: {d.get('expires') or d.get('error') or 'no expiry in the public record'}")
        for a in r["alerts"]:
            console.print(f"  [{'red' if a['severity'] == 'high' else 'yellow'}]{a['message']}[/]")


# --------------------------------------------------------------------------- redesign redirects

@app.command("redirect-plan")
def redirect_plan_cmd(name: str, propose: Annotated[bool, typer.Option(
        "--propose", help="Queue the 'apply' redirects for your approval.")] = False) -> None:
    """Redesign: which old addresses disappear in the new site, and where each should redirect."""
    from . import migrate, proposals as P

    with _db() as conn:
        site = _site(conn, name)
        plan = migrate.plan(conn, site)
        if not plan["items"]:
            console.print(plan.get("note") or f"Every old page ({plan['old_pages']}) still exists in the new site.")
            return
        c = plan["counts"]
        console.print(f"Old site {plan['old_pages']} pages, new site {plan['new_pages']}; {plan['kept']} kept their address. "
                      f"To redirect: {c['apply']} sure, {c['review']} to check, {c['skip']} without a match.")
        t = _table("Old page", "New page", "Bucket", "Clicks 90d", "Linking sites", "Why")
        for i in plan["items"]:
            t.add_row(i["old"], i["target"] or "-", i["bucket"], str(i["clicks_90d"]), str(i["linking_sites"]), i["why"])
        console.print(t)
        if propose:
            try:
                ids = migrate.propose(conn, site, [i for i in plan["items"] if i["bucket"] == "apply"], created_by="cli")
            except P.ProposalError as exc:
                _fail(str(exc))
            console.print(f"Queued {len(ids)} redirect(s) for approval: seo proposals list")


@app.command("lost-urls")
def lost_urls_cmd(name: str,
                  check: Annotated[int, typer.Option(help="How many old addresses to check on the live site.")] = 300,
                  propose: Annotated[bool, typer.Option(
                      "--propose", help="Queue the 'apply' redirects for your approval.")] = False,
                  saved_only: Annotated[bool, typer.Option(
                      "--saved", help="Show the last check instead of running a new one.")] = False) -> None:
    """Old addresses from the Web Archive that now answer 404 with no redirect, and where each should go."""
    from . import proposals as P, wayback

    with _db() as conn:
        site = _site(conn, name)
        if saved_only:
            res = wayback.saved(site["name"])
            if not res:
                _fail(f"No check saved yet. Run: seo lost-urls {site['name']}")
        else:
            console.print("Reading the site's history from the Web Archive (can take a minute) ...")
            res = wayback.check(conn, site, check_limit=max(1, check))
        for e in res.get("archive_errors") or []:
            console.print(f"[yellow]{e}[/]")
        console.print(f"The Web Archive knows {res['archived']:,} page addresses; {res['already_crawled']:,} were in the "
                      f"last crawl. Checked {res['checked']:,} of the other {res['to_check']:,}: {res['live']} live, "
                      f"{res['redirected']} redirect, {len(res['lost'])} lost, {res['other']} other.")
        if res["lost"]:
            t = _table("Old address", "Since", "Answer", "Suggested new page", "Bucket", "Links", "Clicks 90d")
            for x in res["lost"]:
                t.add_row(x["path"], x["first_archived"][:4], str(x["status"]) + (" (after redirect)" if x.get("via_redirect") else ""),
                          x["target"] or "-", x["bucket"], str(x["linking_sites"]), str(x["clicks"]))
            console.print(t)
        if propose:
            try:
                ids = wayback.propose(conn, site, created_by="cli")
            except P.ProposalError as exc:
                _fail(str(exc))
            console.print(f"Queued {len(ids)} redirect(s) for approval: seo proposals list")


# --------------------------------------------------------------------------- what changed

@app.command("changes")
def changes_cmd(name: str,
                before: Annotated[int | None, typer.Option(help="Crawl id to compare from (default: the one before).")] = None,
                after: Annotated[int | None, typer.Option(help="Crawl id to compare to (default: the latest).")] = None,
                as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """What changed on the site between two crawls (unexpected changes first)."""
    from . import drift

    with _db() as conn:
        site = _site(conn, name)
        try:
            out = drift.compare(conn, site, before_id=before, after_id=after)
        except LookupError as exc:
            _fail(str(exc))
    if as_json:
        print(json.dumps(out, indent=2))
        return
    if not out["pages"]:
        console.print(out.get("note") or "Nothing changed between the two crawls.")
        return
    console.print(f"Crawl #{out['before']['id']} -> #{out['after']['id']}: {out['counts']['red']} red, "
                  f"{out['counts']['yellow']} yellow, {out['counts']['expected']} expected")
    if out.get("note"):
        console.print(f"[yellow]{out['note']}[/yellow]")
    style = {"red": "red", "yellow": "yellow", "expected": "dim"}
    for p in out["pages"]:
        console.print(f"[{style[p['level']]}]{p['level'].upper()}[/] {p['url']}")
        for c in p["changes"]:
            tag = f" (approved change #{c['expected']})" if c["expected"] else ""
            console.print(f"    {c['field']}: {c['before']!s:.80} -> {c['after']!s:.80}{tag}")
            if not c["expected"]:
                console.print(f"    [cyan]{c['why']}[/cyan]")


# --------------------------------------------------------------------------- traffic analyses

traffic_app = typer.Typer(help="Search Console analyses: drops and why, decaying pages, low-CTR titles, brand split.",
                          no_args_is_help=True)
app.add_typer(traffic_app, name="traffic")


@traffic_app.command("check")
def traffic_check(name: str,
                  since: Annotated[str | None, typer.Option(help="Diagnose a drop starting on this day (YYYY-MM-DD).")] = None,
                  as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Alerts, and why traffic dropped (if it did)."""
    from . import trends

    with _db() as conn:
        site = _site(conn, name)
        out = {"alerts": trends.anomalies(conn, site), "drop": trends.diagnose_drop(conn, site, since=since)}
    if as_json:
        print(json.dumps(out, indent=2))
        return
    a, d = out["alerts"], out["drop"]
    if a["all_clear"]:
        console.print(f"[green]All clear[/green] (Search Console data until {a['end'] or '-'}).")
    for al in a["alerts"]:
        console.print(f"[{'red' if al['severity'] == 'high' else 'yellow'}]{al['message']}[/]")
    if not d.get("found"):
        console.print(d.get("note", ""))
        return
    console.print(f"\n[bold]Drop since {d['break']}[/bold]: clicks {d['before']['clicks']} -> {d['after']['clicks']} "
                  f"({d['clicks_change']:+.0%}), impressions {d['before']['impressions']} -> {d['after']['impressions']}")
    for c in d["causes"]:
        mark = "[green]fits[/green]" if c["fits"] else "[dim]no[/dim]"
        console.print(f"  {mark} {c['title']}: {c['evidence']}")
        if c["fits"]:
            console.print(f"      [cyan]{c['action']}[/cyan]")
    for p in d["pages"][:5]:
        console.print(f"  {p['page']}: {p['clicks_before']} -> {p['clicks_after']}")


@traffic_app.command("decay")
def traffic_decay(name: str, limit: int = 20) -> None:
    """Pages losing Google clicks, with one action each."""
    from . import trends

    with _db() as conn:
        dec = trends.content_decay(conn, _site(conn, name))
    if not dec["pages"]:
        console.print(dec.get("note") or "No decaying pages.")
    else:
        t = _table("Page", "Peak -> now", "Lost", "Action", "Why")
        for p in dec["pages"][:limit]:
            t.add_row(p["page"], f"{p['clicks_peak']} -> {p['clicks_now']}", f"{p['lost']} ({p['drop']:.0%})",
                      p["action"], p["why"])
        console.print(t)
    if dec.get("not_shown"):
        console.print(f"{len(dec['not_shown'])} indexable page(s) Google did not show in 28 days, e.g. {dec['not_shown'][0]}")


@traffic_app.command("ctr")
def traffic_ctr(name: str, limit: int = 15) -> None:
    """Pages whose titles get fewer clicks than their position should bring."""
    from . import trends

    with _db() as conn:
        g = trends.ctr_gaps(conn, _site(conn, name))
    if not g["pages"]:
        console.print(g.get("note") or "No clear title problems: click rates match the positions.")
        return
    t = _table("Page", "Missed clicks/month", "Searches")
    for p in g["pages"][:limit]:
        t.add_row(p["page"], str(p["missed_clicks"]), ", ".join(p["searches"]))
    console.print(t)


@traffic_app.command("brand")
def traffic_brand(name: str, set_terms: Annotated[list[str] | None, typer.Option(
        "--set", help="Brand terms (repeat the option). Prefix re: for a regular expression.")] = None) -> None:
    """Brand vs non-brand clicks; set your brand terms with --set."""
    from . import trends

    with _db() as conn:
        site = _site(conn, name)
        if set_terms:
            try:
                trends.set_brand_terms(conn, name, set_terms)
            except ValueError as exc:
                _fail(str(exc))
            site = _site(conn, name)
        b = trends.brand_split(conn, site)
    if "current" not in b:
        console.print(b.get("note"))
        return
    console.print(f"Brand terms: {', '.join(b['terms']) or '-'}"
                  f"{' (automatic: set yours with --set)' if b['terms_automatic'] else ''}")
    for label, per in (("Last 28 days", b["current"]), ("28 days before", b["previous"])):
        console.print(f"{label}: brand {per['brand']['clicks']}, non-brand {per['non_brand']['clicks']}, "
                      f"not reported {per['not_reported_clicks']} (total {per['total_clicks']})")
    if b["verdict"]:
        console.print(b["verdict"])
    if b["suggested_terms"]:
        console.print(f"Searches that look like your brand: {', '.join(b['suggested_terms'])}")


# --------------------------------------------------------------------------- launch mode

launch_app = typer.Typer(help="Launch Mode: check a site before it has its domain, then follow its first 90 days.",
                         no_args_is_help=True)
app.add_typer(launch_app, name="launch")

STATE_MARK = {"pass": "[green]✓[/green]", "fail": "[red]✗[/red]", "warn": "[yellow]![/yellow]",
              "unknown": "[dim]?[/dim]", "later": "[dim]·[/dim]", "todo": "[dim]○[/dim]"}


def _launch_call(fn, *args, **kw):
    from . import launch

    try:
        return fn(*args, **kw)
    except launch.LaunchError as exc:
        _fail(str(exc))


@launch_app.command("start")
def launch_start(
    address: Annotated[str, typer.Argument(help="The address the site will have, e.g. youragency.com")],
    preview: Annotated[str, typer.Option(help="Where the site runs now, e.g. http://localhost:4321")],
    name: Annotated[str | None, typer.Option(help="Short name for the site (default: from the address).")] = None,
) -> None:
    """Put a site in Launch Mode: crawl its preview as if it were already on its domain."""
    from . import launch

    with _db() as conn:
        res = _launch_call(launch.start, conn, address, preview, name=name)
    console.print(f"{'Added' if res['new'] else 'Updated'} [bold]{res['site']}[/bold]: {res['base_url']}, "
                  f"read from {res['preview_url']}")
    if res["preview"].get("ok") is False:
        console.print(f"[yellow]{res['preview']['error']}[/yellow]")
    console.print(f"Next: seo crawl {res['site']}   then   seo launch status {res['site']}")


@launch_app.command("status")
def launch_status(name: str, as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """The launch checklist: blockers first, then recommended, then after-launch steps."""
    from . import launch

    with _db() as conn:
        _site(conn, name)
        ov = launch.overview(conn, name)
    if as_json:
        print(json.dumps(ov, indent=2))
        return
    if ov["mode"] == "off":
        _fail(f"{name} is not in Launch Mode. Start it with: seo launch start <address> --preview <url>")
    st = ov["state"]
    console.print(f"[bold]{name}[/bold] {ov['base_url']}  "
                  + (f"preview {st['preview_url']}" if ov["mode"] == "preview" else f"live since {st['launched_at']}"))
    if ov.get("preview") and not ov["preview"]["ok"]:
        console.print(f"[yellow]{ov['preview']['error']}[/yellow]")
    cl = ov["checklist"]
    if cl["crawl"] is None:
        console.print(f"[yellow]Not checked yet. Run: seo crawl {name}[/yellow]")
    groups = {"blocker": "Must pass before launch", "recommended": "Recommended", "after": "After launch"}
    for group, label in groups.items():
        console.print(f"\n[bold]{label}[/bold]")
        for it in (i for i in cl["items"] if i["group"] == group):
            extra = f" ({it['count']})" if it["count"] else ""
            console.print(f"  {STATE_MARK[it['state']]} {it['title']}{extra}"
                          + (f"  [dim]{it['detail']}[/dim]" if it.get("detail") else ""))
            if it["state"] in ("fail", "warn"):
                for u in it["examples"][:3]:
                    console.print(f"      [dim]{u}[/dim]")
                console.print(f"      [cyan]{it['fix']}[/cyan]")
    if ov["mode"] == "preview":
        console.print("\n" + ("[green]Ready to launch.[/green] When the site is on its domain: seo launch live " + name
                              if cl["ready"] else f"[red]{cl['blockers_open']} blocker(s) left.[/red]"))
    else:
        console.print(f"\nDiscovery ladder: seo launch ladder {name}")


@launch_app.command("preview")
def launch_preview(name: str, url: str) -> None:
    """Change where the preview runs."""
    from . import launch

    with _db() as conn:
        _site(conn, name)
        st = _launch_call(launch.set_preview, conn, name, url)
    console.print(f"{name}: preview is now {st['preview_url']}")


@launch_app.command("live")
def launch_live(name: str,
                on: Annotated[str | None, typer.Option("--date", help="Launch day YYYY-MM-DD (default today).")] = None,
                ) -> None:
    """The site is on its real domain now: stop reading the preview and start the 90-day ladder."""
    from . import launch

    with _db() as conn:
        _site(conn, name)
        st = _launch_call(launch.went_live, conn, name, on)
    console.print(f"{name} is live since {st['launched_at']}. Next: seo crawl {name}, then connect Search Console "
                  f"(seo setup or the Setup screen).")


@launch_app.command("ladder")
def launch_ladder(name: str, limit: Annotated[int, typer.Option(help="Pages to list.")] = 25) -> None:
    """How far each page has climbed since launch: live, seen in Google, top 30, top 10, first click."""
    from . import launch

    with _db() as conn:
        site = _site(conn, name)
        lad = launch.ladder(conn, site)
    if not lad["started"]:
        _fail(f"{name} has no launch day yet. When it is live: seo launch live {name}")
    console.print(f"Day {lad['day']} of {lad['days']} since launch ({lad['launched_at']}). "
                  + ("" if lad["gsc_connected"] or lad["data_until"] else "[yellow]Search Console is not connected.[/yellow]"))
    console.print("  ".join(f"{r['label']}: [bold]{r['pages']}[/bold]/{lad['total']}" for r in lad["rungs"]))
    for m in lad["milestones"]:
        console.print(f"  Day {m['day']}: {m['text']} ({m['url']})")
    t = _table("Page", "Reached", "Best pos.", "Impr.", "Clicks")
    labels = dict((k, v) for k, v in launch.RUNGS)
    for p in lad["pages"][:limit]:
        t.add_row(p["url"], labels.get(p["step"], "not confirmed live yet"), str(p["best_position"] or "-"),
                  str(p["impressions"]), str(p["clicks"]))
    console.print(t)
    for p in lad["pages"]:
        if p["hint"]:
            console.print(f"[yellow]{p['url']}[/yellow]: {p['hint']}")


@launch_app.command("stop")
def launch_stop(name: str) -> None:
    """Leave Launch Mode (the site stays; crawls use its address)."""
    from . import launch

    with _db() as conn:
        _site(conn, name)
        launch.stop(conn, name)
    console.print(f"{name}: Launch Mode off.")


# --------------------------------------------------------------------------- audit

SEV_STYLE = {"high": "red", "medium": "yellow", "low": "cyan"}


@app.command("audit")
def audit_cmd(
    name: str,
    severity: Annotated[str | None, typer.Option(help="high, medium or low")] = None,
    discipline: Annotated[str | None, typer.Option(
        help="technical, on_page, schema, internal_linking, performance, geo")] = None,
    limit: Annotated[int, typer.Option(help="Example URLs shown per issue (0 = all).")] = 3,
    as_json: Annotated[bool, typer.Option("--json", help="Print grouped issues as JSON.")] = False,
    rerun: Annotated[bool, typer.Option(help="Re-run the checks on the latest crawl first.")] = True,
) -> None:
    """What's wrong with a site: open issues, worst first, with how to fix each."""
    with _db() as conn:
        site = _site(conn, name)
        if rerun:
            try:
                checks.run_audit(conn, site["id"])
            except LookupError:
                _fail(f"No crawl yet. Run: seo crawl {name}")
        issues = checks.open_issues(conn, site["id"], severity=severity, discipline=discipline)
    groups = checks.grouped(issues, max_urls=limit or 10_000)
    if as_json:
        print(json.dumps({"counts": checks.counts(issues), "issues": groups}, indent=2))
        return
    c = checks.counts(issues)
    console.rule(f"{site['name']} - {c['total']} open issues {c['by_severity']}")
    if not groups:
        console.print("No open issues.")
    for g in groups:
        style = SEV_STYLE[g["severity"]]
        console.print(f"[{style}]{g['severity'].upper():6}[/{style}] [bold]{g['title']}[/bold] "
                      f"({g['count']}) [dim]{g['discipline']} / {g['code']}[/dim]")
        console.print(f"        Fix: {g['fix']}", highlight=False)
        for ex in g["examples"]:
            line = ex.get("url") or "(site-wide)"
            if ex.get("subject"):
                line += f" -> {ex['subject']}"
            console.print(f"        {line}", highlight=False, soft_wrap=True)
        if limit and g["count"] > len(g["examples"]):
            console.print(f"        ... and {g['count'] - len(g['examples'])} more")


# --------------------------------------------------------------------------- Search Console

@gsc_app.command("auth")
def gsc_auth(
    client_secrets: Annotated[str | None, typer.Option(
        help="OAuth 'Desktop app' client JSON from Google Cloud (not needed once saved).")] = None,
    manage: Annotated[bool, typer.Option(
        "--manage/--read-only", help="Also allow adding the site, verifying it and submitting sitemaps (setup).")] = False,
) -> None:
    """Connect Search Console (opens a browser)."""
    with _db() as conn:
        try:
            gsc.authorize(conn, client_secrets, scopes=gsc.SETUP_SCOPES if manage else gsc.SCOPES)
        except (gsc.GSCError, FileNotFoundError, ValueError) as exc:
            _fail(str(exc))
    console.print(f"Search Console connected ({'can set up properties and sitemaps' if manage else 'read-only'}). "
                  "Token stored in the OS keychain.")
    console.print("Next: seo gsc properties")


@gsc_app.command("properties")
def gsc_properties() -> None:
    """List Search Console properties this account can read."""
    try:
        props = gsc.list_properties(gsc.authorized_session())
    except gsc.GSCError as exc:
        _fail(str(exc))
    if not props:
        console.print("No properties found for this Google account.")
        return
    table = _table("property", "permission")
    for p in sorted(props, key=lambda p: p["siteUrl"]):
        table.add_row(p["siteUrl"], p.get("permissionLevel", ""))
    console.print(table)
    console.print("Link one: seo site set-gsc <name> <property>")


@gsc_app.command("pull")
def gsc_pull(name: str, days: Annotated[int, typer.Option(min=1, max=480)] = 90) -> None:
    """Download Search Analytics (pages and queries, per day) into the database."""
    with _db() as conn:
        site = _site(conn, name)
        try:
            with console.status("Downloading Search Console data ..."):
                summary = gsc.pull(conn, site, days=days)
        except gsc.GSCError as exc:
            _fail(str(exc))
    console.print(f"{summary['property']} {summary['start']}..{summary['end']}: "
                  f"{summary['page_rows']} page-day rows, {summary['query_rows']} query rows")


@gsc_app.command("disconnect")
def gsc_disconnect() -> None:
    """Remove the stored Search Console token from this PC."""
    with _db() as conn:
        vault.delete(gsc.KEYRING_REF)
        with conn:
            conn.execute("DELETE FROM connections WHERE provider = 'gsc'")
    console.print("Search Console token removed. To revoke it at Google too: "
                  "myaccount.google.com/permissions")


# --------------------------------------------------------------------------- report

@app.command("report")
def report_cmd(
    name: str,
    as_json: Annotated[bool, typer.Option("--json", help="Print the full report as JSON.")] = False,
    limit: Annotated[int, typer.Option(help="URLs shown per list (0 = all).")] = 5,
) -> None:
    """Page inventory and Search Console summary for a site."""
    with _db() as conn:
        site = _site(conn, name)
        data = report.inventory(conn, site["id"])
    if as_json:
        print(json.dumps(data, indent=2))
        return

    def show(urls: list[str]) -> None:
        for u in urls if limit == 0 else urls[:limit]:
            console.print(f"    {u}", highlight=False, soft_wrap=True)
        if limit and len(urls) > limit:
            console.print(f"    ... and {len(urls) - limit} more (--limit 0 or --json for all)")

    c = data["crawl"]
    console.rule(f"{site['name']} - {site['base_url']}")
    if not c:
        console.print(f"No crawl yet. Run: seo crawl {name}")
    else:
        console.print(f"Crawl #{c['crawl_id']} at {c['finished_at']}"
                      f"{' [yellow](truncated)[/yellow]' if c['truncated'] else ''}; robots.txt: {c['robots_status']}")
        console.print(f"URLs fetched: {c['pages_fetched']}  status: {c['status']}  "
                      f"HTML pages: {c['html_pages']}  indexable: {c['indexable_pages']}")
        for key, urls in c["lists"].items():
            if urls:
                console.print(f"[bold]{key.replace('_', ' ')}[/bold]: {len(urls)}")
                show(urls)
        for key in ("duplicate_titles", "duplicate_meta_descriptions"):
            if c[key]:
                console.print(f"[bold]{key.replace('_', ' ')}[/bold]: {len(c[key])} groups")
                for text, urls in list(c[key].items())[: limit or None]:
                    console.print(f"  \"{text[:80]}\" on {len(urls)} pages", highlight=False)

    g = data["gsc"]
    console.rule("Search Console")
    if not g:
        console.print(f"No Search Console data. Run: seo gsc pull {name}")
        return
    console.print(f"{g['start']}..{g['end']}: {g['clicks']} clicks, {g['impressions']} impressions")
    table = _table("page", "clicks", "impressions", "avg pos")
    for p in g["top_pages"]:
        table.add_row(p["page"], str(p["clicks"]), str(p["impressions"]), str(p["avg_position"] or "-"))
    console.print(table)
    for key in ("in_gsc_not_crawled", "indexable_with_zero_impressions"):
        if g.get(key):
            console.print(f"[bold]{key.replace('_', ' ')}[/bold]: {len(g[key])}")
            show(g[key])


# --------------------------------------------------------------------------- approval queue

prop_app = typer.Typer(help="The approval queue: review, approve, publish, roll back.", no_args_is_help=True)
app.add_typer(prop_app, name="proposals")
RISK_STYLE = {"high": "red", "medium": "yellow", "low": "cyan"}


def _show_value(v) -> str:
    if v is None:
        return "(none)"
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=2)


@prop_app.command("list")
def proposals_list(
    name: Annotated[str | None, typer.Argument(help="Site name (default: all sites).")] = None,
    status: Annotated[str, typer.Option(help="pending, approved, published, rejected, rolled_back or all")] = "pending",
) -> None:
    """Show proposals waiting for you (or with another status)."""
    from . import proposals as P

    with _db() as conn:
        site_id = _site(conn, name)["id"] if name else None
        rows = P.list_(conn, site_id, None if status == "all" else status)
    if not rows:
        console.print(f"No {status if status != 'all' else ''} proposals.")
        return
    many_sites = len({r["site"] for r in rows}) > 1
    table = _table("#", "risk", "change", "page", "proposed", "status")
    for r in rows:
        d = P.as_dict(r)
        short = d["summary"].replace("\n", " ")
        page = f"{r['site']}: {d['path']}" if many_sites else d["path"]
        table.add_row(str(r["id"]), f"[{RISK_STYLE[r['risk']]}]{r['risk']}[/]", d["label"], page,
                      short[:110] + ("..." if len(short) > 110 else ""), r["status"])
    console.print(table)
    console.print("Review one: seo proposals show <#>     Or review them all in the browser: seo ui")


@prop_app.command("show")
def proposals_show(proposal_id: int) -> None:
    """Before/after, reason and history of one proposal."""
    from . import proposals as P

    with _db() as conn:
        try:
            row = P._get(conn, proposal_id)
        except P.ProposalError as exc:
            _fail(str(exc))
        d = P.as_dict(row)
        site = conn.execute("SELECT name FROM sites WHERE id = ?", (row["site_id"],)).fetchone()["name"]
        hist = P.history(conn, proposal_id)
    style = RISK_STYLE[d["risk"]]
    console.rule(f"Proposal #{proposal_id} - {site} - [{style}]{d['risk']} risk[/] - {d['status']}")
    console.print(f"Page:   {d['url']}", highlight=False)
    console.print(f"Change: {d['kind']} ({d['field']})")
    if d["reason"]:
        console.print(f"Why:    {d['reason']}", highlight=False)
    console.print(f"By:     {d['created_by']}{' using ' + d['ai_model'] if d['ai_model'] else ''} at {d['created_at']}")
    console.print("[bold]Before[/bold]")
    console.print(f"  {_show_value(d['before_value'])}", highlight=False)
    console.print("[bold]After[/bold]")
    if d["kind"] in ("redirect", "internal_link"):
        console.print(f"  {d['summary']}", highlight=False)
    elif d["kind"] == "new_post":
        post = d["after_value"]
        console.print(f"  {d['summary']}\n  {post.get('description', '')}\n", highlight=False)
        console.print(post.get("body", ""), highlight=False, markup=False)
    else:
        console.print(f"  {_show_value(d['after_value'])}", highlight=False, markup=False)
    for a in hist["approvals"]:
        console.print(f"  {a['decided_at']} {a['decision']} by {a['decided_by']}"
                      f"{': ' + a['reason'] if a['reason'] else ''}", highlight=False)
    for e in hist["publish_events"]:
        console.print(f"  {e['at']} {e['action']} via {e['adapter']}: {'ok' if e['ok'] else 'FAILED'} "
                      f"{e['detail'] or ''}", highlight=False)
    if d["status"] == "pending":
        extra = f" --confirm \"APPROVE {proposal_id}\"" if d["risk"] == "high" else ""
        console.print(f"Approve: seo proposals approve {proposal_id}{extra}   "
                      f"Reject: seo proposals reject {proposal_id} --reason \"...\"")


@prop_app.command("approve")
def proposals_approve(
    proposal_id: Annotated[int | None, typer.Argument()] = None,
    edit: Annotated[str | None, typer.Option(help="Approve with your own wording instead.")] = None,
    confirm: Annotated[str | None, typer.Option(help="High risk only: type 'APPROVE <#>'.")] = None,
    all_low: Annotated[str | None, typer.Option("--all-low", help="Batch-approve every low-risk proposal of SITE.")] = None,
    publish: Annotated[bool, typer.Option(help="Publish right after approving.")] = False,
    at: Annotated[str | None, typer.Option(help="Schedule the publish, e.g. 2026-11-20T09:00 (local time).")] = None,
) -> None:
    """Approve a proposal (you, never an AI agent)."""
    from . import proposals as P

    with _db() as conn:
        try:
            if all_low:
                ids = P.approve_low_risk(conn, _site(conn, all_low)["id"], decided_by=P.human())
                console.print(f"Approved {len(ids)} low-risk proposals: {ids}")
            elif proposal_id is None:
                _fail("give a proposal number or --all-low <site>")
            else:
                row = P._get(conn, proposal_id)
                if row["risk"] == "high" and confirm is None:
                    confirm = typer.prompt(f"High-risk change. Type 'APPROVE {proposal_id}' to confirm")
                P.approve(conn, proposal_id, decided_by=P.human(), edited_value=edit, typed_confirmation=confirm)
                ids = [proposal_id]
                console.print(f"Approved #{proposal_id}{' (edited)' if edit is not None else ''}.")
            if at:
                from . import jobs

                try:
                    when = jobs.parse_when(at)
                except ValueError as exc:
                    _fail(str(exc))
                for pid in ids:
                    jobs.schedule(conn, pid, when, actor=P.human())
                console.print(f"Scheduled for {when} (UTC); `seo jobs run` (or the nightly task) publishes it.")
            elif publish:
                for pid in ids:
                    _publish_one(conn, pid)
            elif ids:
                console.print("Publish: seo proposals publish " + " ".join(map(str, ids)))
        except P.ProposalError as exc:
            _fail(str(exc))


def _publish_one(conn, pid: int) -> None:
    from . import proposals as P
    from .adapters import AdapterError

    try:
        row = P.publish(conn, pid, actor=P.human())
    except (P.ProposalError, AdapterError) as exc:
        _fail(f"#{pid} not published: {exc}")
    ev = P.history(conn, pid)["publish_events"][-1]
    console.print(f"Published #{pid}: {ev['detail']}. Undo: seo proposals rollback {pid}")


@prop_app.command("reject")
def proposals_reject(proposal_id: int,
                     reason: Annotated[str, typer.Option(help="Why; this teaches future proposals.")]) -> None:
    """Reject a proposal."""
    from . import proposals as P

    with _db() as conn:
        try:
            P.reject(conn, proposal_id, decided_by=P.human(), reason=reason)
        except P.ProposalError as exc:
            _fail(str(exc))
    console.print(f"Rejected #{proposal_id}.")


@prop_app.command("publish")
def proposals_publish(proposal_ids: list[int]) -> None:
    """Apply approved proposals to the live site through its connection."""
    with _db() as conn:
        for pid in proposal_ids:
            _publish_one(conn, pid)


@prop_app.command("rollback")
def proposals_rollback(proposal_id: int) -> None:
    """Undo a published change."""
    from . import proposals as P
    from .adapters import AdapterError

    with _db() as conn:
        try:
            P.rollback(conn, proposal_id, actor=P.human())
        except (P.ProposalError, AdapterError) as exc:
            _fail(str(exc))
        ev = P.history(conn, proposal_id)["publish_events"][-1]
    console.print(f"Rolled back #{proposal_id}: {ev['detail']}")


@prop_app.command("schedule")
def proposals_schedule(
    proposal_id: int,
    when: Annotated[str, typer.Argument(help="Local date/time, e.g. 2026-11-20 or 2026-11-20T09:30; 'none' clears")],
) -> None:
    """Publish an approved proposal later (run by `seo jobs run`)."""
    from . import jobs

    with _db() as conn:
        try:
            utc = None if when.lower() == "none" else jobs.parse_when(when)
            jobs.schedule(conn, proposal_id, utc, actor=P_human())
        except ValueError as exc:
            _fail(str(exc))
    console.print(f"#{proposal_id} {'unscheduled' if utc is None else 'will publish at ' + utc + ' (UTC)'}")


@app.command("results")
def results_cmd(name: Annotated[str | None, typer.Argument()] = None) -> None:
    """Before/after Search Console numbers for published changes (14, 30, 90 days)."""
    from . import jobs
    from . import proposals as P

    with _db() as conn:
        jobs.measure(conn)
        site_id = _site(conn, name)["id"] if name else None
        rows = P.list_(conn, site_id, ("published", "measured"))
    if not rows:
        console.print("No published changes yet.")
        return
    table = _table("#", "change", "page", "published", "window", "clicks", "impressions", "avg position")
    for r in rows:
        d = P.as_dict(r)
        res = d["results"] or {}
        if not res:
            table.add_row(str(d["id"]), d["label"], d["path"], (d["published_at"] or "")[:10],
                          "waiting for data", "", "", "")
        for w, m in sorted(res.items(), key=lambda kv: int(kv[0])):
            b, a = m["before"], m["after"]
            table.add_row(str(d["id"]), d["label"], d["path"], (d["published_at"] or "")[:10], f"{w} days",
                          f"{b['clicks']} -> {a['clicks']}", f"{b['impressions']} -> {a['impressions']}",
                          f"{b['avg_position'] or '-'} -> {a['avg_position'] or '-'}")
    console.print(table)
    console.print("[dim]Equal-length windows before/after publishing; Search Console data only "
                  "(other changes and seasonality also move these numbers).[/dim]")


jobs_app = typer.Typer(help="Unattended runs (nightly crawl/audit, Search Console, scheduled publishes, results).",
                       no_args_is_help=True)
app.add_typer(jobs_app, name="jobs")


@jobs_app.command("run")
def jobs_run(
    crawl: Annotated[bool, typer.Option(help="Re-crawl and audit every site.")] = True,
    gsc_pull: Annotated[bool, typer.Option("--gsc/--no-gsc", help="Pull the last 7 days from Search Console.")] = True,
    trigger: Annotated[str, typer.Option(hidden=True)] = "manual",
) -> None:
    """Run the nightly job once now (crawl + audit, Search Console, speed, scheduled publishes, results, backup)."""
    from . import watch

    with _db() as conn:
        summary = watch.run_nightly(conn, trigger=trigger if trigger in ("manual", "schedule") else "manual",
                                    crawl=crawl, gsc_pull=gsc_pull, log=lambda m: console.print(m, highlight=False))
    if "skipped" in summary:
        _fail(f"Not started: {summary['skipped']}.")
    console.print(f"Run {summary['status']}. Backup: {summary.get('backup') or summary.get('backup_error')}")
    console.print(f"Published {sum(1 for x in summary['published'] if x['ok'])} scheduled change(s); "
                  f"{len(summary['measured'])} new measurement(s).")
    for x in summary["published"]:
        if not x["ok"]:
            console.print(f"[red]#{x['id']} failed: {x['error']}[/red]")


@jobs_app.command("status")
def jobs_status() -> None:
    """Night Watch: recent runs, problems, backups and the scheduled task."""
    from . import watch

    with _db() as conn:
        h = watch.health(conn)
    for w in h["warnings"]:
        console.print(f"[yellow]! {w}[/yellow]")
    table = _table("run", "trigger", "started (UTC)", "status", "problems")
    for r in h["runs"]:
        probs = "; ".join(f"{site}: {', '.join(e)}" for site, e in r["errors"].items()) or (r["error"] or "")
        table.add_row(str(r["id"]), r["trigger"], r["started_at"][:16].replace("T", " "), r["status"], probs)
    console.print(table if h["runs"] else "No runs yet.")
    t = h["task"]
    console.print(f"Scheduled task: {'installed' if t.get('installed') else 'not installed (seo jobs install --yes)' if t.get('installed') is False else 'unknown'}"
                  + (f", next run {t['next_run_time']}" if t.get("next_run_time") else ""))
    console.print(f"Backups: {len(h['backups'])}" + (f", latest {h['backups'][0]['file']}" if h["backups"] else ""))


@app.command("notify")
def notify_cmd(
    action: Annotated[str, typer.Argument(help="on, off, test or status.")] = "status",
) -> None:
    """Desktop notifications after unattended nightly runs (only when something needs you)."""
    from . import notify

    if action == "on":
        notify.set_enabled(True)
        console.print("Notifications on.")
    elif action == "off":
        notify.set_enabled(False)
        console.print("Notifications off.")
    elif action == "test":
        ok = notify.send("SEO Command Center", "Notifications work. You'll hear from it when changes wait for your approval.",
                         force=True)
        console.print("Sent." if ok else "[yellow]Could not show a notification on this system "
                      "(check Windows Settings → System → Notifications).[/yellow]")
    elif action == "status":
        console.print(f"Notifications are {'on' if notify.enabled() else 'off'}.")
    else:
        raise typer.BadParameter("use on, off, test or status")


@app.command("setup")
def setup_cmd(
    address: Annotated[str | None, typer.Argument(help="Your website, e.g. example.com (first time only).")] = None,
    site: Annotated[str | None, typer.Option(help="Which site, when you have several.")] = None,
    install_task: Annotated[bool, typer.Option("--nightly/--no-nightly", help="Install the 3 am Windows task.")] = True,
) -> None:
    """Automatic setup: add the site, check it, connect Search Console, sitemap, nightly runs.

    The easiest way is the Setup screen in the app (seo app). This does the same from the terminal.
    """
    from . import setup

    with _db() as conn:
        if address:
            try:
                found = setup.add_site(conn, address)
            except setup.SetupError as exc:
                _fail(str(exc))
            site = found["name"]
            console.print(f"{'Using' if found['existing'] else 'Added'} {found['base_url']} as '{site}' "
                          f"({'WordPress' if found['platform'] == 'wordpress' else 'website'}).", highlight=False)
        rows = sites.list_sites(conn)
        if not rows:
            _fail("Give your website's address: seo setup example.com")
        site = site or rows[0]["name"]
        _site(conn, site)
        marks = {True: "[green]✓[/green]", False: "[red]✗[/red]", None: "[yellow]•[/yellow]"}
        setup.run_auto(conn, site, install_task=install_task,
                       log=lambda e: console.print(f"{marks[e['ok']]} {e['message']}", highlight=False))
        st = setup.status(conn, site)
    left = [s for s in st["steps"] if s["state"] in ("needs_you", "todo")]
    if not left:
        console.print("[green]Setup complete.[/green]")
        return
    console.print("\nStill to do (the Setup screen in `seo app` walks you through each):")
    for s in left:
        console.print(f"  - {s['title']}: {s['detail']}", highlight=False)


@app.command("backup")
def backup_cmd() -> None:
    """Back up the database now (the nightly run also does this; the last 14 are kept)."""
    from . import watch

    with _db() as conn:
        console.print(f"Saved {watch.backup(conn)}")


@jobs_app.command("install")
def jobs_install(
    at: Annotated[str, typer.Option(help="Daily time, 24h HH:MM.")] = "03:00",
    yes: Annotated[bool, typer.Option("--yes", help="Create the task now (otherwise just print the command).")] = False,
) -> None:
    """Register `seo jobs run` as a daily Windows Task Scheduler task (your user, no admin)."""
    from . import watch

    try:
        cmd = watch.task_command(at)
    except ValueError:
        _fail("--at must be HH:MM (24h)")
    console.print("Command: " + " ".join(f'"{c}"' if " " in c else c for c in cmd), highlight=False)
    if not yes:
        console.print("Run again with --yes to create the task. Remove it later with: "
                      'schtasks /Delete /TN "SEO Command Center nightly" /F')
        return
    try:
        console.print(watch.install_task(at))
    except RuntimeError as exc:
        _fail(str(exc))


@app.command("propose")
def propose_cmd(
    name: str,
    url: str,
    kind: Annotated[str, typer.Argument(help="title, meta_description, h1, schema_jsonld, canonical, robots_meta")],
    value: str,
    reason: Annotated[str, typer.Option(help="Why this change.")] = "",
) -> None:
    """Queue a change by hand (it still needs approval)."""
    from . import proposals as P

    with _db() as conn:
        site = _site(conn, name)
        try:
            pid = P.create(conn, site, url, kind, value, reason=reason, created_by=P.human())
        except P.ProposalError as exc:
            _fail(str(exc))
    console.print(f"Queued proposal #{pid}. Review: seo proposals show {pid}")


# --------------------------------------------------------------------------- off-page (Phase 4)

bl_app = typer.Typer(help="Backlinks: import exports, find links to broken pages, propose redirects.",
                     no_args_is_help=True)
out_app = typer.Typer(help="Outreach: prospects, email drafts (never sent by the tool), live-link checks.",
                      no_args_is_help=True)
cit_app = typer.Typer(help="Business citations checklist and NAP consistency.", no_args_is_help=True)
geo_app = typer.Typer(help="AI-answer citations (Bing AI Performance export, manual checks).", no_args_is_help=True)
app.add_typer(bl_app, name="backlinks")
app.add_typer(out_app, name="outreach")
app.add_typer(cit_app, name="citations")
app.add_typer(geo_app, name="geo")


@bl_app.command("import")
def backlinks_import(name: str, file: str,
                     origin: Annotated[str, typer.Option(help="gsc, bing, ahrefs or csv")] = "csv") -> None:
    """Import a backlinks CSV (Search Console, Bing Webmaster Tools, Ahrefs Webmaster Tools)."""
    from . import offpage

    with _db() as conn:
        site = _site(conn, name)
        try:
            s = offpage.import_backlinks(conn, site, file, origin=origin)
        except (offpage.OffpageError, OSError) as exc:
            _fail(str(exc))
    console.print(f"{s['rows']} rows: {s['added']} new, {s['updated']} updated, {s['skipped']} skipped "
                  f"(columns used: {s['columns']})", highlight=False)
    console.print(f"Next: seo backlinks lost {name}")


@bl_app.command("domains")
def backlinks_domains(name: str, limit: int = 30) -> None:
    """Referring domains: links, followed or not, Domain Rating (from Ahrefs exports), Open PageRank, anchors."""
    from . import authority

    with _db() as conn:
        s = authority.summary(conn, _site(conn, name))
    t = s["totals"]
    console.print(f"{t['referring_domains']} referring domains ({t['followed_domains']} followed), {t['links']} links, "
                  f"{t['new_domains_30d']} new in 30 days" + (f", median DR {t['median_domain_rating']}" if t["median_domain_rating"] else ""))
    table = _table("domain", "links", "followed", "DR", "PageRank", "first seen", "anchors")
    for d in s["domains"][:limit]:
        table.add_row(d["domain"], str(d["links"]), "yes" if d["followed"] else "no", str(d["domain_rating"] or "-"),
                      str(d["page_rank"] if d["page_rank"] is not None else "-"), d["first_seen"] or "-",
                      ", ".join(d["top_anchors"]))
    console.print(table)
    a = s["anchors"]
    if a["total"]:
        console.print("Anchor mix: " + ", ".join(f"{k} {v:.0%}" for k, v in sorted(a["share"].items(), key=lambda x: -x[1])))
        if a["warning"]:
            console.print(f"[yellow]{a['warning']}[/yellow]")


@bl_app.command("authority")
def backlinks_authority(name: str) -> None:
    """Fetch Open PageRank scores (free key) for your site and every referring domain (cached 30 days)."""
    from . import authority

    with _db() as conn:
        site = _site(conn, name)
        domains = [d["domain"] for d in authority.referring_domains(conn, site["id"])]
        try:
            r = authority.page_rank(conn, domains + [authority.domain_of(site["base_url"])])
        except authority.AuthorityError as exc:
            _fail(str(exc))
    own = r["scores"].get(authority.domain_of(site["base_url"]))
    console.print(f"Scored {len(r['scores'])} domains ({r['fetched']} fetched, {r['cached']} from cache). "
                  f"Your site: {own['score'] if own and own['score'] is not None else 'not in Open PageRank yet'}")


@bl_app.command("list")
def backlinks_list(name: str, limit: Annotated[int, typer.Option()] = 30) -> None:
    """Known backlinks, most-linked targets first."""
    with _db() as conn:
        site = _site(conn, name)
        rows = conn.execute("SELECT * FROM backlinks WHERE site_id = ? ORDER BY link_count DESC, target_url LIMIT ?",
                            (site["id"], limit)).fetchall()
        total = conn.execute("SELECT COUNT(*), COUNT(DISTINCT source_url) FROM backlinks WHERE site_id = ?",
                             (site["id"],)).fetchone()
    if not rows:
        console.print(f"No backlinks yet. Export them from Search Console (Links) or Bing Webmaster Tools "
                      f"(Backlinks), then: seo backlinks import {name} <file.csv>")
        return
    table = _table("from", "to", "anchor", "links", "origin", "live")
    for r in rows:
        live = {None: "?", 1: "yes", 0: "NO"}[r["live"]]
        table.add_row(r["source_url"] or "(summary)", r["target_url"], r["anchor"] or "", str(r["link_count"]),
                      r["origin"], live)
    console.print(table)
    console.print(f"{total[0]} backlinks from {total[1]} pages.")


local_app = typer.Typer(help="Local SEO: town and area pages, and what Google Maps needs.", no_args_is_help=True)
app.add_typer(local_app, name="local")


@local_app.command("pages")
def local_pages(name: str, days: Annotated[int, typer.Option(help="Search Console days to read.")] = 90) -> None:
    """Places people search for with your business that have no page of their own (Search Console)."""
    from . import localseo

    with _db() as conn:
        site = _site(conn, name)
        res = localseo.page_ideas(conn, site, days=days)
    if not res["places"]:
        _fail("No town or area known yet: fill in 'Area served' in the business profile (Setup, or seo business set), "
              "or the city with seo site nap.")
    console.print(f"Places served: {', '.join(res['places'])}."
                  + ("" if res["has_search_data"] else " [yellow]No Search Console data yet: no demand shown.[/yellow]"))
    for c in res["covered"]:
        console.print(f"  [green]{c['place']}[/green]: has a page ({c['page']}), {c['impressions']} impressions")
    for i in res["ideas"]:
        console.print(f"  [bold]{i['place']}[/bold]: no page yet, {i['impressions']} impressions"
                      + (f" (e.g. {', '.join(i['queries'][:3])})" if i["queries"] else ""))
    if res["near_me"]["impressions"]:
        console.print(f"'near me' searches: {res['near_me']['impressions']} impressions "
                      f"({', '.join(res['near_me']['queries'][:3])}).")
    if res["ideas"]:
        console.print("A page for a place needs real facts for it: " + "; ".join(res["ideas"][0]["needs"]) + ".")
    console.print(f"[dim]{res['rule']}[/dim]")


@local_app.command("profile")
def local_profile(name: str) -> None:
    """Your Google Business Profile: rating, reviews, hours, photos, and nearby competitors (Places key)."""
    from . import places

    with _db() as conn:
        site = _site(conn, name)
        try:
            with console.status("Asking Google Maps ..."):
                snap = places.check(conn, site)
        except places.PlacesError as exc:
            _fail(str(exc))
        from . import checks

        if checks.latest_crawl(conn, site["id"]):
            checks.run_audit(conn, site["id"])
    if not snap["place_id"]:
        _fail(f"No Google listing whose website is {site['base_url']} (searched: {snap['searched']}). Create or claim "
              "it at business.google.com, or add this website to it.")
    console.print(f"[bold]{snap['name']}[/bold]: {snap['rating'] or '-'} stars, {snap['reviews']} reviews, "
                  f"{snap['photos']} photos, hours {'set' if snap['has_hours'] else '[red]missing[/red]'}, "
                  f"{(snap['status'] or '').replace('_', ' ').lower()}.")
    if snap["query"]:
        console.print(f"In '{snap['query']}' you are " + (f"number {snap['rank']}." if snap["rank"] else "not in the first 20."))
        for c in snap["competitors"]:
            console.print(f"  {c['name']}: {c['rating'] or '-'} stars, {c['reviews']} reviews")


@bl_app.command("bing")
def bl_bing(name: str) -> None:
    """Fetch the links Bing knows to the site (free; needs seo keys set bing). Runs every week by itself."""
    from . import bing

    with _db() as conn:
        site = _site(conn, name)
        try:
            with console.status("Asking Bing ..."):
                res = bing.import_links(conn, site)
        except bing.BingError as exc:
            _fail(str(exc))
    console.print(f"Bing knows {res['links']} links: {res['added']} new, {res['updated']} already known.")


@bl_app.command("broken")
def bl_broken(
    name: str,
    pages: Annotated[list[str], typer.Argument(help="Pages of other sites that fit yours (resource lists, guides).")],
    add: Annotated[bool, typer.Option("--add/--no-add", help="Save pages with a fitting dead link as prospects.")] = True,
) -> None:
    """Broken-link building: dead links on those pages, and your page that could replace each one."""
    from . import linkfinder

    with _db() as conn:
        site = _site(conn, name)
        for url in pages:
            try:
                with console.status(f"Checking the links on {url} ..."):
                    res = linkfinder.scan(conn, site, url)
            except linkfinder.LinkFinderError as exc:
                _fail(str(exc))
            if res.get("skipped"):
                console.print(f"[yellow]{url}: skipped, {res['skipped']}[/yellow]")
                continue
            fits = [d for d in res["dead"] if d["our_page"]]
            console.print(f"[bold]{res['page']}[/bold]: {res['checked']} links checked, {len(res['dead'])} dead, "
                          f"{len(fits)} with a page of yours that fits.")
            for d in res["dead"]:
                offer = f" -> offer {d['our_page']}" if d["our_page"] else " (no page of yours fits)"
                console.print(f"  {d['dead_link']} ({d['why']}, '{d['anchor']}'){offer}")
            if add and fits and linkfinder.add_prospects(conn, site, res):
                console.print("  Saved as a broken-link prospect (Prospects). Nothing is sent.")


@bl_app.command("spam")
def bl_spam(
    name: str,
    disavow: Annotated[str | None, typer.Option(help="Also write a disavow file here (check it before uploading).")] = None,
) -> None:
    """Negative SEO watch: spammy sites linking to you, and sudden jumps in new links."""
    from pathlib import Path

    from . import authority

    with _db() as conn:
        w = authority.spam_watch(conn, _site(conn, name))
    console.print(f"{w['domains']} sites link to you; {w['new_30d']} new in 30 days (usual month: {w['usual_month']:g})."
                  + (" [red]That is an unusual jump.[/red]" if w["spike"] else ""))
    if not w["spam_domains"]:
        console.print("[green]No spammy linking sites found.[/green]")
    for s in w["spam_domains"][:30]:
        console.print(f"  {s['domain']} (since {s['first_seen'] or '?'}): {'; '.join(s['why'])}")
    if w["spam_domains"]:
        console.print("Google ignores most spam links by itself. Disavow only after a manual action or a clear attack.")
    if disavow:
        Path(disavow).write_text(authority.disavow_file(w), encoding="utf-8")
        console.print(f"Disavow file written: {disavow} (check every line before uploading it to Google).")


@bl_app.command("lost")
def backlinks_lost(
    name: str,
    check: Annotated[bool, typer.Option(help="Also fetch targets the last crawl didn't cover.")] = False,
    propose: Annotated[bool, typer.Option(help="Queue a 301 redirect proposal for each (high risk).")] = False,
) -> None:
    """Links from other sites that point at our broken pages, with a redirect suggestion."""
    from . import offpage
    from . import proposals as P

    with _db() as conn:
        site = _site(conn, name)
        lost = offpage.lost_links(conn, site, check_live=check)
        if not lost:
            console.print("No backlinks point at broken pages (of the links imported and the pages checked).")
            return
        table = _table("broken URL", "status", "linking domains", "links", "redirect to", "confidence")
        for t in lost:
            table.add_row(t.target_url, t.status, str(len(t.referring_domains)), str(t.links), t.suggestion or "-",
                          f"{t.confidence:.2f} ({t.why})")
        console.print(table)
        if propose:
            for t in lost:
                try:
                    pid = P.create(conn, site, t.target_url, "redirect", {"to": t.suggestion, "status": 301},
                                   reason=f"{len(t.referring_domains)} sites link to this broken URL ({t.status}); "
                                          f"recover them with a 301 to the closest page ({t.why}).",
                                   created_by=P.human())
                    console.print(f"Queued redirect proposal #{pid} (high risk: approve with --confirm \"APPROVE {pid}\")")
                except P.ProposalError as exc:
                    console.print(f"[yellow]{t.target_url}: {exc}[/yellow]")


@site_app.command("nap")
def site_nap(name: str,
             biz_name: Annotated[str, typer.Option("--name", help="Business name exactly as on listings.")],
             phone: Annotated[str | None, typer.Option()] = None,
             address: Annotated[str | None, typer.Option()] = None,
             city: Annotated[str | None, typer.Option()] = None) -> None:
    """Set the business name/address/phone used for citation checks."""
    with _db() as conn:
        _site(conn, name)
        sites.update_config(conn, name, nap={"name": biz_name, "phone": phone, "address": address, "city": city})
    console.print(f"{name}: NAP saved.")


@out_app.command("add")
def outreach_add(name: str, url: str,
                 tactic: Annotated[str, typer.Option(help="broken_link, unlinked_mention, resource_page, "
                                                         "guest_post, digital_pr, partner, other")],
                 notes: Annotated[str, typer.Option()] = "",
                 contact: Annotated[str | None, typer.Option(help="Name/email of the person (you provide it).")] = None,
                 ) -> None:
    """Add a prospect page; it is fetched once and scored for relevance and spam risk."""
    from . import outreach

    with _db() as conn:
        site = _site(conn, name)
        try:
            r = outreach.add_prospect(conn, site, url, tactic, notes=notes, contact=contact, created_by=P_human())
        except outreach.OutreachError as exc:
            _fail(str(exc))
    console.print(f"Prospect #{r['id']}: relevance {r.get('relevance')}, spam risk {r.get('spam_risk')}")
    for s in r.get("signals", []):
        console.print(f"    {s}", highlight=False)


@out_app.command("list")
def outreach_list(name: str) -> None:
    """Prospects and where each conversation stands."""
    from . import outreach

    with _db() as conn:
        rows = outreach.list_prospects(conn, _site(conn, name)["id"])
    if not rows:
        console.print("No prospects yet: seo outreach add <site> <url> --tactic ...")
        return
    table = _table("#", "page", "tactic", "relevance", "spam risk", "status", "email")
    for r in rows:
        risk = r["spam_risk"]
        risk_s = "-" if risk is None else (f"[red]{risk}[/red]" if risk >= 0.6 else str(risk))
        table.add_row(str(r["id"]), r["url"] or r["domain"], r["tactic"], str(r["relevance"] or "-"), risk_s,
                      r["outreach_status"] or r["status"],
                      f"#{r['outreach_id']} {r['subject'] or ''}" if r["outreach_id"] else "")
    console.print(table)


@out_app.command("draft")
def outreach_draft(name: str, prospect_id: int,
                   our_url: Annotated[str, typer.Option(help="The page of ours you are suggesting.")],
                   detail: Annotated[str, typer.Option(help="e.g. what their dead link pointed to")] = "",
                   sender: Annotated[str, typer.Option(help="Your name for the sign-off.")] = "") -> None:
    """Create an email draft from a plain template (Claude can write a better one via MCP)."""
    from . import outreach

    with _db() as conn:
        site = _site(conn, name)
        try:
            subject, body = outreach.template_draft(conn, site, prospect_id, our_url, sender=sender, detail=detail)
            r = outreach.save_draft(conn, site, prospect_id, subject, body, created_by=P_human())
        except outreach.OutreachError as exc:
            _fail(str(exc))
    console.print(f"Draft #{r['outreach_id']}\nSubject: {subject}\n\n{body}\n", highlight=False)
    for w in r["warnings"]:
        console.print(f"[yellow]! {w}[/yellow]", highlight=False)
    console.print("Edit and send it from your own inbox, then: seo outreach mark "
                  f"{r['outreach_id']} sent")


@out_app.command("show")
def outreach_show(outreach_id: int) -> None:
    """Show an email draft."""
    with _db() as conn:
        r = conn.execute("SELECT o.*, p.url FROM outreach o JOIN backlink_prospects p ON p.id = o.prospect_id "
                         "WHERE o.id = ?", (outreach_id,)).fetchone()
    if r is None:
        _fail(f"no outreach #{outreach_id}")
    console.print(f"#{outreach_id} to {r['url']} [{r['status']}]\nSubject: {r['subject']}\n\n{r['draft_email']}",
                  highlight=False)


@out_app.command("mark")
def outreach_mark(outreach_id: int,
                  status: Annotated[str, typer.Argument(help="approved, sent, replied, live, lost")],
                  link_url: Annotated[str | None, typer.Option(help="Page where the link appeared.")] = None) -> None:
    """Record what happened (you send emails yourself; the tool never does)."""
    from . import outreach

    with _db() as conn:
        try:
            outreach.set_status(conn, outreach_id, status, actor=P_human(), link_url=link_url)
        except outreach.OutreachError as exc:
            _fail(str(exc))
    console.print(f"#{outreach_id}: {status}")


@out_app.command("check")
def outreach_check(name: str, outreach_id: int) -> None:
    """Check whether the link is live on their page (and still live later)."""
    from . import outreach

    with _db() as conn:
        site = _site(conn, name)
        try:
            r = outreach.check_live(conn, site, outreach_id)
        except outreach.OutreachError as exc:
            _fail(str(exc))
    if r["error"]:
        _fail(f"could not check {r['page']}: {r['error']}")
    if r["live"]:
        for link in r["links"]:
            console.print(f"Live: {link['href']} (anchor {link['anchor']!r}, rel {link['rel'] or 'follow'})",
                          highlight=False)
    else:
        console.print(f"No link to the site on {r['page']} yet.", highlight=False)


@cit_app.command("init")
def citations_init(name: str) -> None:
    """Create the checklist of directories worth listing the business on."""
    from . import citations

    with _db() as conn:
        n = citations.init(conn, _site(conn, name))
    console.print(f"Added {n} directories. See: seo citations list {name}")


@cit_app.command("list")
def citations_list(name: str) -> None:
    from . import citations

    with _db() as conn:
        rows = citations.listing(conn, _site(conn, name)["id"])
    if not rows:
        console.print(f"Empty. Start with: seo citations init {name}")
        return
    table = _table("directory", "status", "listing URL", "NAP", "notes")
    for r in rows:
        napx = {None: "", 1: "ok", 0: "[red]mismatch[/red]"}[r["nap_ok"]]
        table.add_row(r["directory"], r["status"], r["url"] or "", napx, r["notes"] or "")
    console.print(table)


@cit_app.command("set")
def citations_set(name: str, directory: str,
                  status: Annotated[str | None, typer.Option(help="todo, submitted, live, rejected, not_relevant")] = None,
                  url: Annotated[str | None, typer.Option(help="Your listing's URL once live.")] = None,
                  notes: Annotated[str | None, typer.Option()] = None) -> None:
    from . import citations

    with _db() as conn:
        try:
            citations.update(conn, _site(conn, name), directory, status=status, url=url, notes=notes)
        except citations.CitationError as exc:
            _fail(str(exc))
    console.print(f"{directory}: updated.")


@cit_app.command("check")
def citations_check(name: str) -> None:
    """Fetch each live listing and check the business name, phone and city match."""
    from . import citations

    with _db() as conn:
        try:
            rows = citations.check_nap(conn, _site(conn, name))
        except citations.CitationError as exc:
            _fail(str(exc))
    if not rows:
        console.print("No live listings with a URL yet (seo citations set ... --status live --url ...).")
    for r in rows:
        console.print(f"{'ok ' if r['nap_ok'] else '[red]FIX[/red]'} {r['directory']}: "
                      + ", ".join(f"{k}={v}" for k, v in r.items() if k not in ("directory", "url", "nap_ok")),
                      highlight=False)


@geo_app.command("import-bing")
def geo_import_bing(name: str, file: str) -> None:
    """Import Bing Webmaster Tools' AI Performance CSV (Copilot citations)."""
    from . import geo, offpage

    with _db() as conn:
        try:
            s = geo.import_bing_ai(conn, _site(conn, name), file)
        except (offpage.OffpageError, OSError) as exc:
            _fail(str(exc))
    console.print(f"Imported {s['rows']} rows (columns {s['columns']}).", highlight=False)


@geo_app.command("log")
def geo_log(name: str,
            engine: Annotated[str, typer.Option(help="chatgpt, perplexity, gemini, google_ai_overviews, claude, ...")],
            prompt: Annotated[str, typer.Option(help="The question you asked.")],
            cited: Annotated[bool, typer.Option("--cited/--not-cited")],
            page: Annotated[str | None, typer.Option(help="Our page that was cited.")] = None,
            note: Annotated[str | None, typer.Option()] = None) -> None:
    """Record a manual AI-answer check (did the answer cite us?)."""
    from . import geo

    with _db() as conn:
        try:
            geo.log_check(conn, _site(conn, name), engine=engine, prompt=prompt, cited=cited, page=page, note=note)
        except ValueError as exc:
            _fail(str(exc))
    console.print("Logged.")


@geo_app.command("report")
def geo_report(name: str) -> None:
    from . import geo

    with _db() as conn:
        r = geo.report(conn, _site(conn, name)["id"])
    if not r["by_month"]:
        console.print("No AI-citation data yet: seo geo import-bing <site> <file.csv> or seo geo log ...")
        return
    table = _table("month", "engine", "citations", "rows")
    for m in r["by_month"]:
        table.add_row(m["month"], m["engine"], str(m["citations"]), str(m["rows"]))
    console.print(table)
    mc = r["manual_checks"]
    console.print(f"Manual checks: cited in {mc['cited']} of {mc['checks']}.")
    for p in r["top_pages"][:10]:
        console.print(f"    {p['citations']:>5}  {p['page']}", highlight=False)


# --------------------------------------------------------------------------- internal links

links_app = typer.Typer(help="Internal links: find places to link a page from.", no_args_is_help=True)
app.add_typer(links_app, name="links")


@links_app.command("suggest")
def links_suggest(
    name: str,
    target_url: str,
    limit: Annotated[int, typer.Option(min=1, max=50)] = 10,
    propose: Annotated[bool, typer.Option(help="Queue every suggestion as a low-risk proposal.")] = False,
) -> None:
    """Find existing text on other pages that could link to TARGET_URL."""
    from . import links
    from . import proposals as P
    from .adapters import AdapterError

    with _db() as conn:
        site = _site(conn, name)
        try:
            found = links.suggest_for_site(conn, site, target_url, limit)
        except (AdapterError, ValueError) as exc:
            _fail(str(exc))
        if not found:
            console.print("No good places found (existing text must contain words from the target's title).")
            return
        table = _table("confidence", "on page", "anchor text", "context")
        for s in found:
            table.add_row(f"{s.confidence:.2f}", s.source_url, s.anchor, f"...{s.context}...")
        console.print(table)
        if propose:
            ids = []
            for s in found:
                try:
                    ids.append(P.create(conn, site, s.source_url, "internal_link",
                                        {"anchor": s.anchor, "target": s.target_url},
                                        reason=f"Internal link (confidence {s.confidence})", created_by=P.human()))
                except P.ProposalError as exc:
                    console.print(f"[yellow]skipped {s.source_url}: {exc}[/yellow]")
            console.print(f"Queued {len(ids)} low-risk proposals: {ids}. Batch-approve in seo ui.")


# --------------------------------------------------------------------------- blog engine

blog_app = typer.Typer(help="Blog engine: topics, briefs, drafts (writing is done by Claude via MCP).",
                       no_args_is_help=True)
app.add_typer(blog_app, name="blog")


@blog_app.command("config")
def blog_config(
    name: str,
    competitor: Annotated[list[str] | None, typer.Option(help="Competitor homepage (repeatable; replaces the list).")] = None,
    service: Annotated[list[str] | None, typer.Option(help="A service you offer (repeatable; replaces the list).")] = None,
    blog_url: Annotated[str | None, typer.Option(help="URL pattern of posts, default /blog/{slug}/")] = None,
) -> None:
    """Set competitors, services and the blog URL pattern used for topic discovery."""
    from .crawler import normalize_url

    changes: dict = {}
    if competitor is not None:
        comps = [normalize_url(c) for c in competitor]
        if not all(comps):
            _fail("competitors must be http(s) URLs")
        changes["competitors"] = comps
    if service is not None:
        changes["services"] = [s.strip() for s in service if s.strip()]
    if blog_url is not None:
        if not blog_url.startswith("/") or "{slug}" not in blog_url:
            _fail("--blog-url must look like /blog/{slug}/ (Git Bash: set MSYS_NO_PATHCONV=1)")
        changes["blog_url"] = blog_url
    with _db() as conn:
        _site(conn, name)
        cfg = sites.update_config(conn, name, **changes)
    console.print(f"competitors: {cfg.get('competitors', [])}")
    console.print(f"services:    {cfg.get('services', [])}")
    console.print(f"blog url:    {cfg.get('blog_url', '/blog/{slug}/')}")


@blog_app.command("topics")
def blog_topics_cmd(
    name: str,
    limit: Annotated[int, typer.Option(min=1, max=100)] = 15,
    competitors: Annotated[bool, typer.Option(help="Read competitor sitemaps for gaps.")] = True,
) -> None:
    """Ranked topic ideas: Search Console, competitor gaps, your services."""
    import asyncio

    from . import blog
    from .proposals import url_path

    with _db() as conn:
        site = _site(conn, name)
        cfg = json.loads(site["config"] or "{}")
        topics = blog.gsc_topics(conn, site["id"]) + blog.service_topics(cfg.get("services") or [])
        own = blog.own_texts(conn, site["id"])
        if competitors and cfg.get("competitors"):
            with console.status("Reading competitor sitemaps ..."):
                topics += asyncio.run(blog.competitor_topics(own, cfg["competitors"]))
        ranked = blog.rank_topics(conn, site["id"], topics, limit)
    if not ranked:
        console.print("No topic ideas yet. Connect Search Console, or add competitors/services: seo blog config")
        return
    table = _table("score", "topic", "intent", "source", "action")
    for t in ranked:
        action = "new post" if t["action"] == "new" else f"refresh {url_path(t['target_url'])}"
        table.add_row(str(t["score"]), t["topic"], t["intent"], t["source"], action)
    console.print(table)
    console.print("Start one: seo blog brief <site> \"<topic>\"   (or ask Claude to write it via MCP)")


@blog_app.command("brief")
def blog_brief_cmd(name: str, topic: str) -> None:
    """Create a brief for a topic."""
    from . import blog

    with _db() as conn:
        site = _site(conn, name)
        try:
            bid = blog.create_brief(conn, site, topic, created_by=P_human())
        except blog.BlogError as exc:
            _fail(str(exc))
        b = blog.get_brief(conn, bid)
    _print_brief(b)


def P_human() -> str:
    from .proposals import human

    return human()


def _print_brief(b: dict) -> None:
    br = b["brief"]
    console.rule(f"Brief #{b['id']}: {b['topic']} ({b['intent']}, {b['status']})")
    if b["action"] == "refresh":
        console.print(f"[yellow]Refresh {b['target_url']} instead of a new post.[/yellow]")
    console.print(f"Words: {br['word_range'][0]}-{br['word_range'][1]}  Schema: {br['schema']}")
    for n in br.get("notes", []):
        console.print(f"Note: {n}", highlight=False)
    if br.get("internal_links_to"):
        console.print("Link to:")
        for l in br["internal_links_to"]:
            console.print(f"    {l['url']}  ({l['title']})", highlight=False)
    if br.get("plan"):
        console.print("Outline: " + " / ".join(br["plan"]["outline"]), highlight=False)
    for d in b.get("drafts", []):
        q = d["quality"]
        console.print(f"Draft v{d['version']} {d['title']!r}: {'PASS' if q.get('passed') else 'FAIL'} "
                      f"score {q.get('score')}", highlight=False)
        for x in q.get("blocking", []):
            console.print(f"    [red]x[/red] {x}", highlight=False)
        for x in q.get("warnings", []):
            console.print(f"    [yellow]![/yellow] {x}", highlight=False)


@blog_app.command("list")
def blog_list_cmd(name: str) -> None:
    """Briefs of a site."""
    from . import blog

    with _db() as conn:
        briefs = blog.list_briefs(conn, _site(conn, name)["id"])
    if not briefs:
        console.print("No briefs yet.")
        return
    table = _table("#", "topic", "intent", "status", "action", "updated")
    for b in briefs:
        table.add_row(str(b["id"]), b["topic"], b["intent"], b["status"], b["action"], b["updated_at"] or "")
    console.print(table)


@blog_app.command("show")
def blog_show_cmd(brief_id: int) -> None:
    """A brief, its plan and its drafts' quality reports."""
    from . import blog

    with _db() as conn:
        try:
            _print_brief(blog.get_brief(conn, brief_id))
        except blog.BlogError as exc:
            _fail(str(exc))


@app.command("speed")
def speed_cmd(
    name: str,
    pages: Annotated[int, typer.Option(min=1, max=50, help="How many important pages to test.")] = 5,
    url: Annotated[list[str] | None, typer.Option(help="Test this URL (repeatable) instead of picking pages.")] = None,
    device: Annotated[str, typer.Option(help="both (phone and desktop, the default), mobile or desktop.")] = "both",
    desktop: Annotated[bool, typer.Option("--desktop", help="Desktop only (same as --device desktop).")] = False,
) -> None:
    """Speed and Core Web Vitals (Lighthouse on this PC, or Google's API when a key is set)."""
    from . import checks as C
    from . import speed

    device = "desktop" if desktop else device
    if device not in ("both", "mobile", "desktop"):
        _fail("--device must be both, mobile or desktop")
    devices = ["mobile", "desktop"] if device == "both" else [device]
    with _db() as conn:
        site = _site(conn, name)
        try:
            with console.status("Testing ...") as st:
                results = []
                for dev in devices:  # phone and desktop, like the dashboard's Page speed button
                    results += speed.test_site(conn, site, urls=url, limit=pages, device=dev,
                                               progress=lambda i, n, u, d=dev: st.update(f"Testing {d} {i}/{n}: {u}"))
        except speed.SpeedError as exc:
            _fail(str(exc))
        if C.latest_crawl(conn, site["id"]):
            C.run_audit(conn, site["id"])
    table = _table("page", "device", "perf", "LCP", "CLS", "TBT", "weight", "source", "top fix")
    for r in results:
        if r.error:
            table.add_row(r.url, r.device, "-", "-", "-", "-", "-", r.source, f"[red]{r.error}[/red]")
            continue
        lab, f = r.lab, r.field or {}
        lcp = f.get("lcp_ms") or lab.get("lcp_ms")
        table.add_row(r.url, r.device, str(r.scores.get("performance", "-")),
                      f"{lcp / 1000:.1f}s" if lcp else "-",
                      f"{(f.get('cls') if f.get('cls') is not None else lab.get('cls') or 0):.2f}",
                      f"{round(lab['tbt_ms'])}ms" if lab.get("tbt_ms") is not None else "-",
                      f"{lab['page_bytes'] / 1e6:.1f}MB" if lab.get("page_bytes") else "-",
                      r.source + (" + real visitors" if r.field else ""),
                      r.opportunities[0]["title"] if r.opportunities else "")
    console.print(table)


kw_app = typer.Typer(help="Keywords from Search Console: rank tracker, groups, countries and devices.",
                     no_args_is_help=True)
app.add_typer(kw_app, name="keywords")


@kw_app.command("track")
def kw_track(name: str, query: str,
             target: Annotated[str | None, typer.Option(help="The page that should rank for it.")] = None) -> None:
    """Add a keyword to the rank tracker."""
    from . import keywords as K
    from . import proposals as P

    with _db() as conn:
        r = K.track(conn, _site(conn, name)["id"], query, target, actor=P.human())
    console.print(f"Tracking [bold]{r['query']}[/bold].")


@kw_app.command("untrack")
def kw_untrack(name: str, query: str) -> None:
    """Remove a keyword from the rank tracker."""
    from . import keywords as K
    from . import proposals as P

    with _db() as conn:
        ok = K.untrack(conn, _site(conn, name)["id"], query, actor=P.human())
    console.print("Removed." if ok else "That keyword was not tracked.")


@kw_app.command("ranks")
def kw_ranks(name: str) -> None:
    """Tracked keywords: position now, change over 7 and 28 days, best, ranking page."""
    from . import keywords as K

    with _db() as conn:
        site = _site(conn, name)
        data = K.rank_tracker(conn, site["id"])
        sugg = K.suggestions(conn, site["id"], limit=5)
    table = _table("keyword", "position", "7 days", "28 days", "best", "ranking page")
    fmt = lambda v: "-" if v is None else (f"[green]+{v}[/green]" if v > 0 else f"[red]{v}[/red]" if v < 0 else "0")  # noqa: E731
    for k in data["keywords"]:
        table.add_row(k["query"], str(k["position"] or "-"), fmt(k["change_7d"]), fmt(k["change_28d"]), str(k["best"] or "-"),
                      (k["ranking_url"] or "-") + (" [yellow](not the target page)[/yellow]" if k["wrong_page"] else ""))
    console.print(table if data["keywords"] else "No tracked keywords yet: seo keywords track <site> \"<keyword>\"")
    if sugg:
        console.print("Worth tracking: " + ", ".join(f"{s['query']} ({s['position']})" for s in sugg))


@kw_app.command("groups")
def kw_groups(name: str, days: int = 28) -> None:
    """Searches that mean the same thing, grouped, with what to do about each group."""
    from . import keywords as K

    with _db() as conn:
        rows = K.groups(conn, _site(conn, name)["id"], days)
    table = _table("group", "keywords", "clicks", "impressions", "position", "what to do")
    for g in rows[:30]:
        table.add_row(g["name"], str(g["size"]), str(g["clicks"]), str(g["impressions"]), str(g["position"] or "-"),
                      g["opportunity"] or "")
    console.print(table)


@kw_app.command("ideas")
def kw_ideas(
    seed: str,
    site: Annotated[str | None, typer.Option(help="Mark which ideas this site already ranks for.")] = None,
    lang: Annotated[str, typer.Option(help="Language code, e.g. en, de, ur.")] = "en",
    country: Annotated[str, typer.Option(help="Country code, e.g. us, gb, pk.")] = "us",
    deep: Annotated[bool, typer.Option(help="Also try seed + a..z (about 45 lookups instead of 18).")] = False,
) -> None:
    """Keyword ideas: Google search-box suggestions, questions, and your own Search Console searches."""
    from . import ideas

    with _db() as conn:
        sid = _site(conn, site)["id"] if site else None
        try:
            with console.status("Asking Google's search box ...") as st:
                r = ideas.ideas(conn, sid, seed, lang=lang, country=country, deep=deep,
                                progress=lambda i, n: st.update(f"Lookup {i}/{n}"))
        except ideas.IdeasError as exc:
            _fail(str(exc))
    table = _table("group", "ideas", "you rank for")
    for g in r["groups"][:40]:
        table.add_row(g["name"], ", ".join(g["keywords"][1:8]) + (" ..." if g["size"] > 8 else ""), f"{g['covered']}/{g['size']}")
    console.print(table)
    if r["questions"]:
        console.print("[bold]Questions people ask:[/bold] " + " · ".join(r["questions"][:15]))
    console.print(f"{len(r['ideas'])} ideas from {r['requests']} lookup(s) (others from the 7-day cache). "
                  + (r["note"] or ""))


@kw_app.command("where")
def kw_where(name: str, days: int = 28) -> None:
    """Clicks and positions by country and by device."""
    from . import keywords as K

    with _db() as conn:
        sid = _site(conn, name)["id"]
        parts = [(dim, K.breakdown(conn, sid, dim, days)) for dim in ("country", "device")]
    for dim, rows in parts:
        table = _table(dim, "clicks", "share", "impressions", "position", "change")
        for r in rows[:15]:
            table.add_row(r["name"], str(r["clicks"]), f"{r['share']:.0%}", str(r["impressions"]), str(r["position"] or "-"),
                          f"{r['clicks_change']:+d}")
        console.print(table if rows else f"No {dim} data yet (run seo gsc pull).")


logs_app = typer.Typer(help="Server access logs: which search-engine and AI crawlers really visit.", no_args_is_help=True)
app.add_typer(logs_app, name="logs")


@logs_app.command("import")
def logs_import(name: str, file: str) -> None:
    """Import an access log (common/combined format, plain or .gz). Only bot visits are kept, no IP addresses."""
    from pathlib import Path

    from . import logs
    from . import proposals as P

    with _db() as conn:
        site = _site(conn, name)
        try:
            s = logs.import_log(conn, site["id"], Path(file).read_bytes(), name=Path(file).name, actor=P.human())
        except (logs.LogError, OSError, EOFError) as exc:
            _fail(str(exc))
    console.print(f"{s['lines']:,} lines, {s['bot_requests']:,} bot requests ({s['from']} to {s['to']}): {', '.join(s['bots']) or 'no known bots'}")


@logs_app.command("report")
def logs_report(name: str) -> None:
    """Bot visits: who came, how often, which pages, which errors, and pages Googlebot skipped."""
    from . import logs

    with _db() as conn:
        r = logs.report(conn, _site(conn, name)["id"])
    if not r["bots"]:
        console.print("No logs imported yet: seo logs import <site> <access.log>")
        return
    console.print(f"{r['range']['from']} to {r['range']['to']}")
    table = _table("bot", "kind", "requests", "pages", "last seen", "errors (4xx/5xx)")
    for b in r["bots"]:
        table.add_row(b["bot"], b["kind"].replace("_", " "), f"{b['hits']:,}", str(b["pages"]), b["last_seen"],
                      str(b["status"].get("4xx", 0) + b["status"].get("5xx", 0)))
    console.print(table)
    if r["errors"]:
        console.print("Errors served to bots: " + ", ".join(f"{e['path']} ({e['status']} x{e['hits']})" for e in r["errors"][:8]))
    if r["not_crawled"]:
        console.print(f"{len(r['not_crawled'])} indexable page(s) Googlebot did not request in this period, e.g. {r['not_crawled'][0]}")


@app.command("claude-plugin")
def claude_plugin_cmd() -> None:
    """Prepare the Claude Code plugin (claude-plugin/) for this PC and print how to install it."""
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    plugin = repo / "claude-plugin"
    if not (plugin / ".claude-plugin" / "plugin.json").exists():
        _fail(f"plugin folder not found at {plugin}")
    exe = Path(sys.executable).with_name("seo-mcp.exe" if sys.platform == "win32" else "seo-mcp")
    if not exe.exists():
        _fail(f"{exe} not found; reinstall the engine (pip install -e .)")
    # Claude Code copies an installed plugin to its own cache, so the server path must be absolute.
    (plugin / ".mcp.json").write_text(json.dumps(
        {"mcpServers": {"seo-command-center": {"command": exe.as_posix(), "args": []}}}, indent=2) + "\n", encoding="utf-8")
    console.print(f"Wrote {plugin / '.mcp.json'} (server: {exe})")
    console.print("Install it in Claude Code (from the repo folder):", highlight=False)
    console.print(f"  claude plugin marketplace add \"{repo.as_posix()}\"", highlight=False)
    console.print("  claude plugin install seo-command-center@seo-command-center-local", highlight=False)
    console.print("Then try: /seo-command-center:audit mysite   /seo-command-center:weekly-review mysite", highlight=False)


@app.command("client-report")
def client_report_cmd(
    name: str,
    days: Annotated[int, typer.Option(min=7, max=180, help="Period to cover.")] = 28,
    pdf: Annotated[bool, typer.Option(help="Also print a PDF (needs Chromium).")] = True,
    open_it: Annotated[bool, typer.Option("--open", help="Open the HTML report when done.")] = False,
) -> None:
    """Shareable report (HTML + PDF): Google search, published changes, health, speed, backlinks, AI visibility."""
    import webbrowser
    from pathlib import Path

    from . import client_report

    with _db() as conn:
        with console.status("Writing the report ..."):
            r = client_report.save(conn, _site(conn, name), days, pdf=pdf)
    console.print(f"HTML: {r['html_path']}")
    if r["pdf_path"]:
        console.print(f"PDF:  {r['pdf_path']}")
    elif pdf:
        console.print(f"[yellow]No PDF: {r['pdf_error']}[/yellow]")
    if open_it:
        webbrowser.open(Path(r["html_path"]).as_uri())


@app.command("audit-report")
def audit_report_cmd(
    name: str,
    pdf: Annotated[bool, typer.Option(help="Also print an A4 PDF (needs Chromium).")] = True,
    out: Annotated[str | None, typer.Option(help="Folder for the files (default: the reports folder).")] = None,
    pages: Annotated[int, typer.Option(min=1, max=30, help="Key pages reviewed one by one.")] = 10,
    read_pages: Annotated[bool, typer.Option(
        "--read-pages/--no-read-pages",
        help="Read the key pages again (politely, your own site only) for heading outlines, keyword tables and "
             "image sizes.")] = False,
    open_it: Annotated[bool, typer.Option("--open", help="Open the report when done.")] = False,
    visual: Annotated[bool, typer.Option(
        "--visual/--no-visual",
        help="Take phone and desktop screenshots of the key pages first (UI/UX review). On by default.")] = True,
    design_review: Annotated[bool, typer.Option(
        "--design-review/--no-design-review",
        help="Also let Claude Code review the screenshots like a designer. Uses the Claude Code login on this PC "
             "(counts against your Claude plan), or is billed per use if ANTHROPIC_API_KEY is set. On by default.")] = True,
) -> None:
    """Client-ready website audit (HTML + PDF): scores, priorities, findings by area, page by page, roadmap."""
    import webbrowser
    from pathlib import Path

    from . import audit_report

    with _db() as conn:
        site = _site(conn, name)
        with console.status("Taking screenshots for the UI/UX review, then writing the website audit ..."
                            if visual else "Writing the website audit ..."):
            try:
                r = audit_report.save(conn, site, pdf=pdf, folder=Path(out) if out else None, pages_limit=pages,
                                      read_live=read_pages, visual=visual,
                                      design_review=visual and design_review)
            except LookupError as exc:
                _fail(str(exc))
    console.print(f"{r['findings']} findings, overall score {r['overall'] if r['overall'] is not None else '-'}/100")
    console.print(f"HTML: {r['html_path']}")
    if r["pdf_path"]:
        console.print(f"PDF:  {r['pdf_path']} ({r['pages']} pages, {r['pdf_bytes'] / 1e6:.1f} MB)")
    elif pdf:
        console.print(f"[yellow]No PDF: {r['pdf_error']}[/yellow]")
    if r.get("visual_error"):
        console.print(f"[yellow]UI/UX review skipped: {r['visual_error']}[/yellow]")
    if r.get("live_error"):
        console.print(f"[yellow]Could not read the pages again ({r['live_error']}); used the stored crawl.[/yellow]")
    if open_it:
        webbrowser.open(Path(r["pdf_path"] or r["html_path"]).as_uri())


@app.command("index-check")
def index_check_cmd(
    name: str,
    pages: Annotated[int, typer.Option(min=1, max=2000, help="Look up at most this many pages now.")] = 100,
) -> None:
    """Is each page in Google? Asks Search Console (URL Inspection, free). Runs every night too."""
    from . import checks, gsc, indexwatch, jobs

    with _db() as conn:
        site = _site(conn, name)
        if not site["gsc_property"]:
            _fail(f"Search Console is not connected for {name}: run seo gsc auth, then seo site set-gsc {name} <property>.")
        session = jobs._gsc_session()
        if session is None:
            _fail("Not signed in to Search Console (or the sign-in expired): run seo gsc auth.")
        with console.status("Asking Google ...") as st:
            res = indexwatch.run(conn, site, session, limit=pages)
            st.update("Updating the audit ...")
            if checks.latest_crawl(conn, site["id"]):
                checks.run_audit(conn, site["id"])
        if res.get("skipped"):
            _fail(res["skipped"])
        s = indexwatch.summary(conn, site)
    console.print(f"Looked up {res['checked']} pages. In Google: {s['indexed']} of the {s['checked']} pages checked "
                  f"({s['pages']} pages should be in Google).")
    if res.get("error"):
        console.print(f"[yellow]Stopped early: {res['error']}[/yellow]")
    if s["not_indexed"]:
        table = _table("page", "Google says", "dropped?")
        for m in s["not_indexed"][:50]:
            table.add_row(m["url"], m["coverage"] or "not indexed", "yes" if m["dropped"] else "")
        console.print(table)
        console.print("What to do for each page is in the audit (Issues: 'Google has not indexed this page').")


@app.command("hack-check")
def hack_check_cmd(name: str) -> None:
    """Signs of a hack: what Googlebot and visitors from Google get, compared with a normal visit. Runs every night."""
    from . import checks, hackwatch

    with _db() as conn:
        site = _site(conn, name)
        with console.status("Opening the key pages three ways ..."):
            res = hackwatch.run(conn, site)
            if checks.latest_crawl(conn, site["id"]):
                checks.run_audit(conn, site["id"])
        if res.get("skipped"):
            _fail(res["skipped"])
        spam = conn.execute("""SELECT COUNT(*) FROM issues WHERE site_id = ? AND resolved_at IS NULL
                               AND code IN ('spam_pages', 'spam_links_out')""", (site["id"],)).fetchone()[0]
    if not res["problems"]:
        console.print(f"[green]No sign of a hack on the {res['checked']} key pages[/green]: Googlebot and visitors from "
                      "Google get the same page as you.")
    for p in hackwatch.alerts(res):
        console.print(f"[red]{p['message']}[/red]")
    if spam:
        console.print(f"[red]{spam} spam pages or pages with spam links found in the last crawl (see Issues).[/red]")


@app.command("handoff")
def handoff_cmd(
    name: str,
    refs: Annotated[list[str] | None, typer.Argument(help="Only these refs (SEO-01 PERF-02 ...). None = all.")] = None,
) -> None:
    """Write the fix list for your website builder (another AI tool, a developer): every finding with its pages
    and the crawler's detail, as Markdown plus JSON. Re-crawl afterwards to see which findings are gone."""
    from . import handoff

    with _db() as conn:
        site = _site(conn, name)
        try:
            out = handoff.save(conn, site, refs)
        except ValueError as exc:
            _fail(str(exc))
    console.print(f"{out['findings']} findings.\n  {out['md']}\n  {out['json']}", highlight=False)


@app.command("fix")
def fix_cmd(
    name: str,
    refs: Annotated[list[str] | None, typer.Argument(help="Finding refs from the audit (SEO-01 PERF-02 ...). "
                                                         "None = all main findings.")] = None,
    list_only: Annotated[bool, typer.Option("--list", help="Only list what would be fixed.")] = False,
    no_claude: Annotated[bool, typer.Option("--no-claude", help="Rules only: no AI at all.")] = False,
) -> None:
    """Fix audit findings. Fixed rules go first (free, no AI, every edit checked with the audit's own tests);
    Claude Code only gets what needs judgement (writing, photos, design). Coded sites: edits on a review branch,
    one 'Code fixes' proposal with the diff. Other sites (WordPress ...): one proposal per page change. Nothing
    goes live until you approve."""
    from . import fixer, rulefix

    with _db() as conn:
        site = _site(conn, name)
        items = fixer.tasks(conn, site, refs)
        route = fixer.route(site)
        if list_only or not items:
            free = set(rulefix.fixable_codes())
            for t in items:
                who = "rules" if t.get("code") in free else "claude"
                console.print(f"  {t['ref']:8} {t['severity']:8} {who:7} {t['title']}", highlight=False)
            if not items:
                console.print("Nothing to fix (crawl the site first, or check the refs).")
            return
        console.print(f"{len(items)} findings -> " + ("code changes on a review branch" if route == "code"
                                                      else "proposals in the approval queue"))
        connected = json.loads(site["config"] or "{}").get("adapter") in ("git", "wordpress")
        if not connected:
            console.print("[yellow]This website is not connected: nothing on it will change. Fixes are only saved as "
                          "drafts in Approvals until you connect it (seo setup / the app's Setup).[/yellow]")
        if no_claude or not fixer.claude_path():
            console.print("Rules only: free, no AI.")
        elif os.environ.get("ANTHROPIC_API_KEY", "").strip():
            console.print("Rules first (free). Then Claude Code, billed per use by Anthropic (ANTHROPIC_API_KEY is set).")
        else:
            console.print("Rules first (free). Then Claude Code on this PC's Claude login (counts against your Claude plan).")
        with console.status("Fixing (rules first; Claude Code can take several minutes) ...") as spinner:
            try:
                out = fixer.run(conn, site, refs, progress=lambda m: spinner.update(m), use_claude=not no_claude)
            except fixer.FixError as exc:
                _fail(str(exc))
    for f in out.get("rule_fixed") or []:
        console.print(f"  [green]fixed by rule[/green] {f.get('ref', '')}: {f.get('what', '')}", highlight=False)
        if f.get("partial"):
            console.print(f"      [yellow]not all:[/yellow] {f['partial']}", highlight=False)
    for f in out.get("fixed") or []:
        console.print(f"  [green]fixed by Claude[/green] {f.get('ref', '')}: {f.get('what', '')}", highlight=False)
    for f in out.get("needs_owner") or []:
        console.print(f"  [yellow]needs you[/yellow] {f.get('ref', '')}: {f.get('why', '')}", highlight=False)
    if out.get("route") == "code":
        if out.get("changed"):
            console.print(f"Branch {out['branch']}: {out['stat']}. Review and approve proposal "
                          f"#{out['proposals'][0]} (seo proposals show {out['proposals'][0]} or the app's Approvals).")
        else:
            console.print("No code was changed.")
    else:
        console.print(f"{len(out.get('proposals') or [])} proposals waiting in Approvals.")


@app.command("inspect")
def inspect_cmd(
    url: str,
    site: Annotated[str | None, typer.Option(help="Add this site's data (Search Console, links in, speed).")] = None,
    render: Annotated[bool, typer.Option(help="Also load it in a browser and compare (catches JavaScript-only content).")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the full report as JSON.")] = False,
) -> None:
    """Everything about one page: indexable?, content, structured data, social tags, images, links, headers."""
    from . import inspector
    from .crawler import site_key

    try:
        with console.status("Inspecting ..."):
            rep = inspector.inspect(url, do_render=render)
    except inspector.InspectError as exc:
        _fail(str(exc))
    if site:
        with _db() as conn:
            s = _site(conn, site)
            if "summary" in rep and site_key(rep["http"].get("final_url") or rep["url"]) == site_key(s["base_url"]):
                rep = inspector.with_site_data(conn, s, rep)
    if as_json:
        console.print_json(json.dumps(rep, default=str))
        return
    h, ix = rep["http"], rep["indexability"]
    console.print(f"[bold]{rep['url']}[/bold]  HTTP {h['status']} · {h['response_ms']} ms · {h['bytes'] / 1000:.0f} KB"
                  + (f" · {len(h['redirects'])} redirect(s) → {h['final_url']}" if h["redirects"] else ""))
    console.print("[green]Indexable[/green]" if ix["indexable"] else f"[red]Not indexable:[/red] {'; '.join(ix['reasons'])}")
    c = rep.get("content")
    if c:
        console.print(f"Title ({c['title_length']}): {c['title'] or '-'}")
        console.print(f"Description ({c['meta_description_length']}): {c['meta_description'] or '-'}")
        console.print(f"H1: {' | '.join(c['h1s']) or '-'} · {c['word_count']} words · lang {c['lang'] or '-'}")
        sd = rep["structured_data"]
        console.print(f"Structured data: {', '.join(sorted({i['type'] for i in sd['jsonld']})) or 'none'}"
                      + (f" · {len(sd['errors'])} broken block(s)" if sd["errors"] else ""))
        console.print(f"Links: {rep['links']['internal']} internal, {rep['links']['external']} external · "
                      f"Images: {rep['images']['total']} ({rep['images']['missing_alt']} without alt)")
    rd = rep.get("rendered")
    if rd:
        console.print(f"Browser render: {rd.get('note') or rd.get('error')}" if not rd.get("available") or rd.get("error")
                      else f"Browser render: {len(rd['differences'])} difference(s) from the plain HTML")
    if rep.get("site"):
        s = rep["site"]
        console.print(f"Search Console: {s['search']['clicks']} clicks, {s['search']['impressions']} impressions"
                      f" · {len(s['inbound_links'])} internal link(s) in")
    if rep.get("summary"):
        table = _table("severity", "finding")
        for f in rep["summary"]:
            table.add_row(f["severity"], f["text"])
        console.print(table)
    elif "summary" in rep:
        console.print("[green]No problems found on this page.[/green]")


keys_app = typer.Typer(help="Free API keys (stored in Windows Credential Manager).", no_args_is_help=True)
app.add_typer(keys_app, name="keys")
KEYS = {"psi": ("psi:key", "Google PageSpeed Insights / CrUX API key"),
        "openpagerank": ("openpagerank:key", "Open PageRank API key"),
        "bing": ("bing:key", "Bing Webmaster Tools API key (Settings > API Access; backlinks)"),
        "places": ("places:key", "Google Places API key (Business Profile and reviews; needs billing on, free amount)"),
        "dataforseo": ("dataforseo:auth", "DataForSEO login and API password, as login:password (paid; see seo paid)")}


@keys_app.command("set")
def keys_set(which: Annotated[str, typer.Argument(help="psi, openpagerank, bing, places or dataforseo")]) -> None:
    """Store an API key safely (you paste it; it is never shown or written to a file)."""
    if which not in KEYS:
        _fail(f"unknown key {which!r}; one of {sorted(KEYS)}")
    value = typer.prompt(KEYS[which][1], hide_input=True).strip()
    if which == "dataforseo":
        from . import paid
        try:
            value = paid.parse_auth(value)
        except paid.PaidError as exc:
            _fail(str(exc))
    elif len(value) < 10:
        _fail("that does not look like an API key")
    vault.put(KEYS[which][0], value)
    console.print(f"{KEYS[which][1]} saved.")


@keys_app.command("list")
def keys_list() -> None:
    for k, (ref, label) in KEYS.items():
        console.print(f"{k:13} {label}: {'set' if vault.get(ref) else 'not set'}")


paid_app = typer.Typer(help="Optional paid data (DataForSEO) with a hard monthly budget. Off until you set a cap.",
                       no_args_is_help=True)
app.add_typer(paid_app, name="paid")


@paid_app.command("status")
def paid_status() -> None:
    """Budget and setup."""
    from . import paid

    with _db() as conn:
        b = paid.budget(conn)
    console.print(f"DataForSEO: {'set up' if b['configured'] else 'not set up (seo keys set dataforseo)'}. "
                  f"{b['month']}: ${b['spent_usd']:.2f} spent of a ${b['cap_usd']:.2f} cap.")


@paid_app.command("cap")
def paid_cap(dollars: float) -> None:
    """Set the monthly spending cap in US dollars (0 = no paid calls at all)."""
    from . import paid

    with _db() as conn:
        try:
            b = paid.set_cap(conn, dollars, actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    console.print(f"Monthly cap set to ${b['cap_usd']:.2f} (${b['spent_usd']:.2f} spent this month).")


@paid_app.command("volumes")
def paid_volumes(keywords: list[str], country: str = "us", lang: str = "en",
                 difficulty: Annotated[bool, typer.Option(help="Also get keyword difficulty.")] = True) -> None:
    """Monthly Google searches (and difficulty) for keywords. Cached 30 days; counts against the cap."""
    from . import paid

    with _db() as conn:
        try:
            r = paid.keyword_metrics(conn, keywords, country=country, lang=lang, with_difficulty=difficulty, actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    table = _table("keyword", "searches/month", "difficulty", "cpc")
    for k, m in r["metrics"].items():
        table.add_row(k, str(m.get("volume") if m.get("volume") is not None else "-"),
                      str(m.get("difficulty") if m.get("difficulty") is not None else "-"),
                      f"{m['cpc']:.2f}" if m.get("cpc") else "-")
    console.print(table)
    b = r["budget"]
    console.print(f"{r['fetched']} fetched, {r['from_cache']} from cache. ${b['spent_usd']:.2f} of ${b['cap_usd']:.2f} spent this month.")


@paid_app.command("serp")
def paid_serp(keyword: str, country: str = "us", lang: str = "en") -> None:
    """Live top 10 Google results for a keyword."""
    from . import paid

    with _db() as conn:
        try:
            rows = paid.serp(conn, keyword, country=country, lang=lang, actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    table = _table("#", "domain", "title")
    for r in rows:
        table.add_row(str(r["position"]), r["domain"] or "", r["title"] or "")
    console.print(table)


@paid_app.command("track")
def paid_track(name: str, keywords: Annotated[list[str] | None, typer.Argument()] = None,
               ai_overview: Annotated[bool, typer.Option(help="Also load Google's AI Overview (double price).")] = True) -> None:
    """Queue this week's Google rank checks (desktop + mobile, with AI Overview). Results arrive within minutes:
    run `seo paid ranks NAME` later (the nightly job also collects them)."""
    from . import dfs, paid

    with _db() as conn:
        try:
            out = dfs.post_rank_tasks(conn, _site(conn, name), keywords=keywords or None, ai_overview=ai_overview,
                                     actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    console.print(f"{out['posted']} rank checks queued.")


@paid_app.command("ranks")
def paid_ranks(name: str) -> None:
    """Tracked Google positions, the change since the last check, and whether an AI Overview cites you."""
    from . import dfs, paid

    with _db() as conn:
        site = _site(conn, name)
        try:
            dfs.collect(conn, actor=P_human())
        except paid.PaidError as exc:
            console.print(f"[yellow]Could not collect new results: {exc}[/yellow]")
        r = dfs.ranks(conn, site)
        maps = dfs.maps_report(conn, site)
    if not r["rows"]:
        console.print("No tracked positions yet. Run: seo paid track " + name)
    else:
        table = _table("keyword", "device", "position", "change", "AI Overview")
        for x in r["rows"]:
            pos = x["position"]
            change = "-" if pos is None or x["previous"] is None else f"{x['previous'] - pos:+d}"
            aio = ("cites you" if x["ai_cited"] else "yes") if x["ai_overview"] else "-"
            table.add_row(x["keyword"], x["device"], str(pos) if pos else "not in top 10", change, aio)
        console.print(table)
        console.print(f"Checked {r['date'][:10]}. AI Overview on {r['ai_overview_share']:.0%} of searches; "
                      f"cites you on {r['ai_cited']}.")
    for m in maps:
        console.print(f"Maps '{m['keyword']}' ({m['date'][:10]}): top 3 at {m['top3_share']:.0%} of grid points, "
                      f"top 10 at {m['top10_share']:.0%}, average rank {m['average']}.")


@paid_app.command("maps-grid")
def paid_maps_grid(name: str, keyword: str, lat: float, lng: float,
                   spacing_km: Annotated[float, typer.Option(help="Distance between grid points.")] = 1.0) -> None:
    """Check Google Maps rank on a 5x5 grid around the business (25 checks, about $0.02)."""
    from . import dfs, paid

    with _db() as conn:
        try:
            out = dfs.post_maps_grid(conn, _site(conn, name), keyword, lat=lat, lng=lng, spacing_km=spacing_km,
                                     actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    console.print(f"{out['posted']} of {out['points']} grid points queued. See them with: seo paid ranks {name}")


@paid_app.command("ideas")
def paid_ideas(name: str, seeds: list[str], country: str = "us", lang: str = "en", limit: int = 100) -> None:
    """Keyword ideas with search volume, difficulty and intent (DataForSEO Labs)."""
    from . import dfs, paid

    with _db() as conn:
        try:
            rows = dfs.keyword_ideas(conn, _site(conn, name), seeds, country=country, lang=lang,
                                     limit=max(10, min(limit, 1000)), actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    table = _table("keyword", "searches/month", "difficulty", "intent", "cpc")
    for r in rows:
        table.add_row(r["keyword"], str(r["volume"] if r["volume"] is not None else "-"),
                      str(r["difficulty"] if r["difficulty"] is not None else "-"), r["intent"] or "-",
                      f"{r['cpc']:.2f}" if r.get("cpc") else "-")
    console.print(table)


@paid_app.command("mentions")
def paid_mentions(name: str, platform: Annotated[str, typer.Option(help="chat_gpt or google")] = "chat_gpt") -> None:
    """AI answers (ChatGPT or Google AI Overviews) that mention or cite the site. Saved to AI visibility."""
    from . import dfs, paid

    if platform not in ("chat_gpt", "google"):
        _fail("platform must be chat_gpt or google")
    with _db() as conn:
        try:
            out = dfs.llm_mentions(conn, _site(conn, name), platform=platform, actor=P_human())
        except paid.PaidError as exc:
            _fail(str(exc))
    console.print(f"{out['recorded']} answers saved to AI visibility (seo geo status {name}).")


addons_app = typer.Typer(help="Optional paid add-ons (DataForSEO, Claude API, Perplexity). Each is off until you connect "
                              "a key AND set a monthly cap above $0. Everything else stays free.", no_args_is_help=True)
app.add_typer(addons_app, name="addons")


@addons_app.command("list")
def addons_list() -> None:
    """Each add-on: connected or not, cap, spend this month, what it adds."""
    from . import addons

    with _db() as conn:
        rows = addons.status(conn)
    for a in rows:
        state = "ACTIVE" if a["active"] else ("connected, cap $0 (off)" if a["connected"] else "not connected")
        console.print(f"[bold]{a['name']}[/bold] ({a['id']}): {state}. {a['month']}: ${a['spent_usd']:.2f} of "
                      f"${a['cap_usd']:.2f}. Suggested cap ${a['suggested_cap']}.")
        for line in a["adds"]:
            console.print(f"  + {line}")
        if a["id"] == "anthropic":
            s = a["settings"]
            console.print(f"  Model: {s['model']} (change: seo addons model). Engines: {', '.join(s['visibility_engines'])}. "
                          f"Drafts: {'on' if s['drafts'] else 'off'}.")


@addons_app.command("connect")
def addons_connect(addon_id: str) -> None:
    """Save the add-on's key in Windows Credential Manager (asked for, hidden)."""
    from . import addons, paid

    if addon_id not in addons.BY_ID:
        _fail(f"Unknown add-on. Choose: {', '.join(addons.BY_ID)}")
    key = typer.prompt(addons.BY_ID[addon_id]["key_label"], hide_input=True)
    with _db() as conn:
        try:
            addons.connect(conn, addon_id, key, actor=P_human())
        except (addons.AddonError, paid.PaidError) as exc:
            _fail(str(exc))
    console.print(f"Saved. Nothing is spent until you set a cap: seo addons cap {addon_id} "
                  f"{addons.BY_ID[addon_id]['suggested_cap']}")


@addons_app.command("disconnect")
def addons_disconnect(addon_id: str) -> None:
    """Remove the saved key."""
    from . import addons

    with _db() as conn:
        try:
            addons.disconnect(conn, addon_id, actor=P_human())
        except addons.AddonError as exc:
            _fail(str(exc))
    console.print("Key removed.")


@addons_app.command("cap")
def addons_cap(addon_id: str, dollars: float) -> None:
    """Monthly spending cap in US dollars (0 = off)."""
    from . import addons, paid

    with _db() as conn:
        try:
            b = addons.set_cap(conn, addon_id, dollars, actor=P_human())
        except (addons.AddonError, paid.PaidError) as exc:
            _fail(str(exc))
    console.print(f"{addon_id}: cap ${b['cap_usd']:.2f} a month (${b['spent_usd']:.2f} spent this month).")


@addons_app.command("test")
def addons_test(addon_id: str) -> None:
    """Check the saved key works (a free call where the service has one)."""
    from . import addons

    with _db() as conn:
        try:
            console.print(addons.test(conn, addon_id)["message"])
        except Exception as exc:
            _fail(f"Test failed: {exc}")


@addons_app.command("model")
def addons_model(model: Annotated[str | None, typer.Argument()] = None,
                 drafts: Annotated[bool | None, typer.Option(help="Nightly title/description drafts.")] = None) -> None:
    """Pick the Claude model (cost per check shown) and turn nightly drafts on or off."""
    from . import ai

    if model or drafts is not None:
        try:
            ai.set_settings(model=model, drafts=drafts)
        except ai.AIError as exc:
            _fail(str(exc))
    cur = ai.settings()
    table = _table("model", "", "per AI check", "per draft")
    for m, v in ai.CLAUDE_MODELS.items():
        table.add_row(m, "selected" if m == cur["model"] else "", f"${ai.estimate_check(m):.3f}", f"${ai.estimate_draft(m):.4f}")
    console.print(table)
    console.print(f"Drafts: {'on' if cur['drafts'] else 'off'}.")


@addons_app.command("ai-check")
def addons_ai_check(name: str) -> None:
    """Ask Claude / Perplexity the site's tracked questions now (the nightly job does this weekly)."""
    from . import ai

    with _db() as conn:
        out = ai.run_checks(conn, _site(conn, name), actor=P_human())
    console.print(f"{out['checked']} questions checked, ${out['spent']:.3f} spent.")
    if out["stopped"]:
        console.print(f"[yellow]{out['stopped']}[/yellow]")
    for e in out["errors"]:
        console.print(f"[red]{e}[/red]")


visual_app = typer.Typer(help="Rendered pages: phone and desktop screenshots, first-screen checks, design review.",
                         no_args_is_help=True)
app.add_typer(visual_app, name="visual")


def _print_findings(items: list[dict]) -> None:
    colour = {"critical": "red", "high": "red", "medium": "yellow", "low": "cyan"}
    for f in items:
        who = f" (by {f['recorded_by']}, #{f['id']})" if f.get("recorded_by") else ""
        console.print(f"[{colour[f['severity']]}]{f['severity'].upper()}[/] [bold]{f['title']}[/bold] "
                      f"[dim]{f['area']}, effort {f['effort']}{who}[/dim]", highlight=False)
        console.print(f"  Found: {f['found']}", highlight=False)
        console.print(f"  Why: {f['why']}", highlight=False)
        for step in f["fix"]:
            console.print(f"  - {step}", highlight=False)
        if f.get("screenshot"):
            console.print(f"  [dim]Screenshot: {f['screenshot']}[/dim]", highlight=False)


@visual_app.command("capture")
def visual_capture(
    name: str,
    url: Annotated[list[str] | None, typer.Option("--url", help="Page to capture (repeat). Default: key pages.")] = None,
    max_pages: Annotated[int, typer.Option(help="Pages to pick when no --url is given.")] = 8,
) -> None:
    """Open key pages on a phone and a desktop screen, save screenshots and check what visitors see first."""
    from . import visual

    with _db() as conn:
        site = _site(conn, name)
        try:
            data = visual.capture(conn, site, urls=url or None, max_pages=max_pages,
                                  progress=lambda i, n, u: console.print(f"[{i}/{n}] {u}", highlight=False))
        except visual.VisualError as exc:
            _fail(str(exc))
        found = visual.findings(conn, site)
    for p in data["pages"]:
        for vp, v in p["viewports"].items():
            if v.get("error"):
                console.print(f"[red]{p['path']} ({vp}): {v['error']}[/red]", highlight=False)
    console.print(f"Screenshots: {visual.site_dir(name)}", highlight=False)
    _print_findings(found)
    if not found:
        console.print("No problems found on the first screens.")


@visual_app.command("findings")
def visual_findings(name: str) -> None:
    """The latest rendered-page findings, plus design-review findings recorded by a person or Claude."""
    from . import visual

    with _db() as conn:
        site = _site(conn, name)
        data = visual.facts(name)
        if not data:
            _fail(f"No capture yet. Run: seo visual capture {name}")
        auto = visual.findings(conn, site)
    console.print(f"Captured {data['captured_at']} ({len(data['pages'])} pages).")
    _print_findings(auto)
    expert = visual.expert_findings(name)
    if expert:
        console.print("\n[bold]Design review[/bold]")
        _print_findings(expert)


@visual_app.command("review")
def visual_review(name: str) -> None:
    """Paid: send the key screenshots to Claude for a design review (needs the Claude add-on and a cap above $0)."""
    from . import ai, paid

    with _db() as conn:
        try:
            out = ai.design_review(conn, _site(conn, name), actor=P_human())
        except (ai.AIError, paid.PaidError) as exc:
            _fail(str(exc))
    console.print(f"{out['added']} design findings saved (${out['cost']:.3f}, {out['model']}). See: seo visual findings {name}")


def P_human() -> str:  # noqa: N802 (the approving person, as in proposals)
    from . import proposals as P
    return P.human()


@app.command("app")
def app_cmd(
    install: Annotated[bool, typer.Option("--install", help="Add Start-menu and desktop shortcuts.")] = False,
    uninstall: Annotated[bool, typer.Option("--uninstall", help="Remove the shortcuts.")] = False,
    practice: Annotated[bool, typer.Option("--practice", help="Open the practice sandbox in the window.")] = False,
) -> None:
    """Open the dashboard in its own desktop window (or add Start-menu shortcuts)."""
    from . import app as desktop

    if install:
        try:
            made = desktop.install_shortcuts()
        except RuntimeError as exc:
            _fail(str(exc))
        for lnk in made:
            console.print(f"Created {lnk}", highlight=False)
        console.print("Open it from the Start menu: type \"SEO Command Center\".")
        return
    if uninstall:
        for lnk in desktop.remove_shortcuts():
            console.print(f"Removed {lnk}", highlight=False)
        from . import notify

        if notify.unregister():
            console.print("Removed the notification registration.")
        return
    desktop.run(demo=practice)


@app.command("ui")
def ui_cmd(
    port: Annotated[int, typer.Option(help="Local port (0 = pick a free one).")] = 8765,
    open_browser: Annotated[bool, typer.Option("--open/--no-open", help="Open the dashboard in a browser.")] = True,
) -> None:
    """Open the approval-queue dashboard (local only; Ctrl+C to stop)."""
    from . import watch

    try:
        watch.catch_up_in_background()  # a missed nightly run happens in the background
    except Exception:  # never stop the dashboard opening
        pass
    _serve_dashboard(port, open_browser)


@app.command("mcp")
def mcp_cmd() -> None:
    """Run the local MCP server on stdio (what Claude Desktop / Claude Code launch)."""
    from .mcp_server import main

    main()


if __name__ == "__main__":
    app()
