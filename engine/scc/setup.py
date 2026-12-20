"""Setup assistant: from a website address to a fully running tool, with as few clicks as possible.

The owner types the site's address and clicks one button. Everything that needs no new
input then runs by itself: detect the platform, add the site, first crawl and audit,
link the matching Search Console property, submit the sitemap, pull the first data,
install the nightly task and turn on notifications.

It stops only where a person must decide or hand something over, and says exactly what:
- the Google client file (Google Cloud cannot be set up by a program on the owner's behalf),
- Google sign-in (the owner grants permission on Google's own screen),
- adding Google's ownership tag to the website (a change to the live site: its own Approve click),
- the WordPress application password or Git folder (only needed to publish fixes),
- free API keys (optional).

Only the dashboard (with its session token) and the CLI reach these functions; the MCP
server has no setup tools, so an AI assistant can never sign in, verify or change settings.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import audit, gsc, sites, vault
from .config import USER_AGENT, utcnow
from .crawler import normalize_url

TRANSPORT: httpx.BaseTransport | None = None  # tests inject a mock transport
KEYS = {"psi": ("psi:key", "Google PageSpeed Insights API key"),
        "openpagerank": ("openpagerank:key", "Open PageRank API key"),
        "bing": ("bing:key", "Bing Webmaster Tools API key"),
        "places": ("places:key", "Google Places API key (Business Profile, reviews)")}
KEY_LINKS = {"psi": "https://developers.google.com/speed/docs/insights/v5/get-started#APIKey",
             "openpagerank": "https://www.domcop.com/openpagerank/auth/signup",
             "bing": "https://learn.microsoft.com/en-us/bingwebmaster/getting-access",
             "places": "https://developers.google.com/maps/documentation/places/web-service/get-api-key"}
GOOGLE_LINKS = {
    "project": "https://console.cloud.google.com/projectcreate",
    "search_console_api": "https://console.cloud.google.com/apis/library/searchconsole.googleapis.com",
    "verification_api": "https://console.cloud.google.com/apis/library/siteverification.googleapis.com",
    "consent": "https://console.cloud.google.com/auth/overview",
    "audience": "https://console.cloud.google.com/auth/audience",
    "client": "https://console.cloud.google.com/auth/clients/create",
}


class SetupError(RuntimeError):
    pass


# --------------------------------------------------------------------------- 1. the website

def _client(**kw) -> httpx.Client:
    return httpx.Client(transport=TRANSPORT, follow_redirects=True, timeout=20,
                        headers={"User-Agent": USER_AGENT}, **kw)


def _name_for(host: str, taken: set[str]) -> str:
    host = host[4:] if host.startswith("www.") else host
    if re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):  # an IP address: no word to name it by
        host = "site"
    base = re.sub(r"[^a-z0-9-]", "-", host.split(".")[0].lower()).strip("-") or "site"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def bot_firewall(r: httpx.Response) -> str | None:
    """The bot firewall that answered instead of the site (Cloudflare, Akamai, ...), or None."""
    if r.status_code not in (401, 403, 405, 429, 503):
        return None
    h = {k.lower(): v.lower() for k, v in r.headers.items()}
    body = r.text[:3000].lower() if "html" in h.get("content-type", "") or not h.get("content-type") else ""
    if "cf-mitigated" in h or ("cloudflare" in h.get("server", "") and ("challenge" in body or "just a moment" in body
                                                                      or "attention required" in body)):
        return "Cloudflare's bot protection"
    if "x-datadome" in h or "datadome" in body:
        return "DataDome bot protection"
    if "akamai" in h.get("server", "") or "akamaighost" in h.get("server", "") or "_abck" in h.get("set-cookie", ""):
        return "Akamai's bot protection"
    if "perimeterx" in body or "px-captcha" in body or "_pxhd" in h.get("set-cookie", ""):
        return "HUMAN (PerimeterX) bot protection"
    if "sucuri" in h.get("server", "") or "x-sucuri-id" in h:
        return "the Sucuri firewall"
    if "incapsula" in body or "x-iinfo" in h:
        return "Imperva bot protection"
    if "captcha" in body:
        return "a captcha check"
    return None


def detect(address: str, *, taken: set[str] | None = None) -> dict:
    """Open the site once: its real address (after redirects), platform and a short name."""
    address = address.strip()
    if not address:
        raise SetupError("Type your website's address, for example example.com")
    if not re.match(r"^https?://", address, re.I):
        address = "https://" + address
    url = normalize_url(address)
    if not url or not urlsplit(url).hostname or "." not in urlsplit(url).hostname:
        raise SetupError(f"{address!r} does not look like a website address.")
    try:
        with _client() as c:
            r = c.get(url)
    except httpx.HTTPError as exc:
        if url.startswith("https://"):  # some small sites still have no certificate
            try:
                with _client() as c:
                    r = c.get("http://" + url[len("https://"):])
            except httpx.HTTPError:
                raise SetupError(f"Could not open {url}: {type(exc).__name__}. Check the address and that the site is online.") from None
        else:
            raise SetupError(f"Could not open {url}: {type(exc).__name__}. Check the address and that the site is online.") from None
    if r.status_code >= 400:
        wall = bot_firewall(r)
        if wall:
            raise SetupError(
                f"{url} is protected by {wall}, which blocks automated visitors (error {r.status_code}), so its pages "
                "can't be read. The site is up; it just doesn't let audit tools in. For a client's site, ask them to "
                "allow the user agent \"SEOCommandCenterBot\" in their firewall, then try again.")
        raise SetupError(f"{url} answered with error {r.status_code}. Check the address, or try again when the site is up.")
    final = str(r.url)
    parts = urlsplit(final)
    base = normalize_url(f"{parts.scheme}://{parts.netloc}/")
    html = r.text[:400_000] if "html" in r.headers.get("content-type", "") else ""
    wordpress = bool(re.search(r"/wp-content/|/wp-includes/|<meta[^>]+generator[^>]+WordPress", html, re.I)
                     or "wp-json" in r.headers.get("link", ""))
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return {"address": address, "base_url": base, "https": parts.scheme == "https",
            "platform": "wordpress" if wordpress else "custom",
            "name": _name_for(parts.hostname or "site", taken or set()),
            "title": re.sub(r"\s+", " ", title.group(1)).strip()[:120] if title else None}


def add_site(conn: sqlite3.Connection, address: str) -> dict:
    taken = {r["name"] for r in sites.list_sites(conn, clients=True)}
    found = detect(address, taken=taken)
    for row in sites.list_sites(conn, clients=True):
        if normalize_url(row["base_url"]) == found["base_url"]:
            if sites.is_client_audit(row):  # audited for a client before: now it becomes one of the owner's sites
                sites.update_config(conn, row["name"], client_audit=None)
            return {**found, "name": row["name"], "existing": True}
    sites.add_site(conn, found["name"], found["base_url"], found["platform"])
    return {**found, "existing": False}


# --------------------------------------------------------------------------- 2. Google client file

def find_client_files() -> list[Path]:
    """client_secret*.json files in the usual places (newest first): Downloads, Documents, Desktop."""
    home = Path.home()
    places = [home / "Downloads", home / "Documents", home / "Desktop", home / "Documents" / "scc", home / "OneDrive" / "Documents"]
    found: dict[Path, float] = {}
    for d in places:
        try:
            for p in d.glob("client_secret*.json"):
                if p.is_file() and p.stat().st_size < 20_000:
                    found[p.resolve()] = p.stat().st_mtime
        except OSError:
            continue
    return sorted(found, key=found.get, reverse=True)


def import_client(*, path: str | None = None, content: bytes | None = None) -> dict:
    if path is not None:
        p = Path(path)
        if not re.fullmatch(r"client_secret.*\.json", p.name) or not p.is_file():
            raise SetupError("Choose the client_secret_….json file you downloaded from Google Cloud.")
        content = p.read_bytes()
    if not content or len(content) > 20_000:
        raise SetupError("That file is empty or too big to be a Google client file.")
    try:
        data = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise SetupError("That file is not JSON. Download the client file again from Google Cloud → Credentials.") from None
    try:
        return gsc.save_client(data)
    except gsc.GSCError as exc:
        raise SetupError(str(exc)) from None


def auto_import_client() -> dict | None:
    """Pick up a Google client file already on this PC (the most recent valid one)."""
    if gsc.client_config():
        return None
    for p in find_client_files():
        try:
            return {**import_client(path=str(p)), "file": str(p)}
        except SetupError:
            continue
    return None


# --------------------------------------------------------------------------- 3. Google sign-in (in the browser)

_signin: dict = {"state": "idle", "error": None, "at": None}
_signin_lock = threading.Lock()


def signin_state() -> dict:
    return dict(_signin)


def start_signin(*, timeout: int = 300) -> dict:
    """Open Google's consent screen in the browser; finishes in the background."""
    if not gsc.client_config():
        raise SetupError("Add the Google client file first.")
    with _signin_lock:
        if _signin["state"] == "waiting":
            return signin_state()
        _signin.update(state="waiting", error=None, at=utcnow())

    def work() -> None:
        from . import db

        conn = db.connect()
        try:
            gsc.authorize(conn, scopes=gsc.SETUP_SCOPES, timeout=timeout)
            _signin.update(state="done", error=None, at=utcnow())
        except Exception as exc:  # shown on the Setup screen
            msg = str(exc) or type(exc).__name__
            if "timed out" in msg.lower() or isinstance(exc, (TimeoutError,)):
                msg = "The Google window was not finished in time. Click Sign in with Google again."
            elif "access_denied" in msg:
                msg = ("Google said access was denied. If it mentioned 'testing' or 'test users', add your Google "
                       "address under Google Cloud → Google Auth Platform → Audience → Test users, then try again.")
            _signin.update(state="failed", error=msg, at=utcnow())
        finally:
            conn.close()

    threading.Thread(target=work, name="scc-google-signin", daemon=True).start()
    return signin_state()


# --------------------------------------------------------------------------- 4. Search Console

def _config(site: sqlite3.Row) -> dict:
    return json.loads(site["config"] or "{}")


def link_property(conn: sqlite3.Connection, name: str, *, session=None) -> dict:
    """Link the site to its Search Console property if the owner already has one."""
    site = sites.get_site(conn, name)
    session = session or gsc.authorized_session()
    prop = gsc.find_property(gsc.list_properties(session), site["base_url"])
    if prop:
        if prop != site["gsc_property"]:
            sites.set_gsc_property(conn, name, prop)
        return {"status": "linked", "property": prop}
    return {"status": "needs_verification", "property": None,
            "method": verification_method(site)}


def verification_method(site: sqlite3.Row) -> str:
    adapter = _config(site).get("adapter")
    return "FILE" if adapter == "git" else "META"  # WordPress (connector) and manual both use the meta tag


def verification_code(conn: sqlite3.Connection, name: str, *, session=None) -> dict:
    """Google's ownership code for this site, and how it would be placed (shown before the owner approves)."""
    site = sites.get_site(conn, name)
    session = session or gsc.authorized_session()
    method = verification_method(site)
    token = gsc.verification_token(session, site["base_url"], method)
    adapter = _config(site).get("adapter")
    if method == "FILE":
        how = f"Add the file {token} to the site's public folder (Git commit), so Google can open {site['base_url']}{token}"
    elif adapter == "wordpress":
        how = "Add Google's ownership tag to your homepage through the connector plugin"
    else:
        how = "Paste this tag into your homepage's <head> (your site builder has a 'header code' or 'Google verification' box)"
    sites.update_config(conn, name, gsc_verification={"method": method, "token": token, "at": utcnow()})
    return {"method": method, "token": token, "how": how, "automatic": adapter in ("wordpress", "git")}


def _meta_code(token: str) -> str:
    m = re.search(r'content="([^"]+)"', token)
    return m.group(1) if m else token


def place_verification(conn: sqlite3.Connection, name: str, *, approved_by: str) -> dict:
    """The owner approved it: put Google's tag/file on the site through its publishing connection."""
    from . import adapters

    site = sites.get_site(conn, name)
    pending = _config(site).get("gsc_verification")
    if not pending:
        raise SetupError("Get Google's verification code first.")
    adapter_kind = _config(site).get("adapter")
    if adapter_kind not in ("wordpress", "git"):
        raise SetupError("This site has no publishing connection, so the tag must be added by hand; then click Check.")
    adapter = adapters.for_site(site)
    if pending["method"] == "FILE":
        static = _config(site).get("static_dir", "public")
        res = adapter.add_static_file(f"{static.strip('/')}/{pending['token']}", f"google-site-verification: {pending['token']}\n",
                                      message="SEO Command Center: Google Search Console verification file")
    else:
        res = adapter.set_google_verification(_meta_code(pending["token"]))
    audit.log(conn, "setup.gsc_verification_placed", actor=approved_by, site_id=site["id"],
              detail={"method": pending["method"], "detail": res.detail})
    return {"placed": True, "detail": res.detail}


def finish_verification(conn: sqlite3.Connection, name: str, *, session=None) -> dict:
    """Ask Google to check the tag/file; on success add the property and link it."""
    site = sites.get_site(conn, name)
    pending = _config(site).get("gsc_verification")
    if not pending:
        raise SetupError("Get Google's verification code first.")
    session = session or gsc.authorized_session()
    try:
        gsc.verify(session, site["base_url"], pending["method"])
    except gsc.GSCError as exc:
        if "API is not turned on" in str(exc):
            raise SetupError(f"{exc} Link: {GOOGLE_LINKS['verification_api']}") from None
        raise SetupError("Google could not find the ownership " + ("file" if pending["method"] == "FILE" else "tag")
                         + " on your homepage yet. If you just added it, wait a minute (a Git site must finish "
                           "deploying) and click Check again.") from None
    gsc.add_property(session, site["base_url"])
    sites.set_gsc_property(conn, name, site["base_url"])
    sites.update_config(conn, name, gsc_verification={**pending, "verified_at": utcnow()})
    audit.log(conn, "setup.gsc_verified", site_id=site["id"], detail={"property": site["base_url"]})
    return {"status": "linked", "property": site["base_url"]}


def sitemap_for(conn: sqlite3.Connection, site: sqlite3.Row) -> str | None:
    row = conn.execute("SELECT sitemaps FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                       (site["id"],)).fetchone()
    loaded = json.loads(row["sitemaps"] or "[]") if row else []
    preferred = [u for u in loaded if re.search(r"/(sitemap_index|sitemap-index|wp-sitemap|sitemap)\.xml$", u)]
    return (preferred or loaded or [None])[0]


def submit_sitemap(conn: sqlite3.Connection, name: str, *, session=None) -> dict:
    site = sites.get_site(conn, name)
    if not site["gsc_property"]:
        raise SetupError("Link Search Console first.")
    sitemap = sitemap_for(conn, site)
    if not sitemap:
        return {"submitted": None, "note": "No sitemap found on the site. Most site builders make one; the audit lists it as an issue."}
    session = session or gsc.authorized_session()
    gsc.submit_sitemap(session, site["gsc_property"], sitemap)
    sites.update_config(conn, name, gsc_sitemap={"url": sitemap, "submitted_at": utcnow()})
    audit.log(conn, "setup.sitemap_submitted", site_id=site["id"], detail={"sitemap": sitemap})
    return {"submitted": sitemap}


# --------------------------------------------------------------------------- 5. publishing connection

MCP_CONNECTOR_VERSION = (0, 3, 0)


def _version(text: str | None) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:3])


def connect_wordpress(conn: sqlite3.Connection, name: str, username: str, password: str,
                      api_base: str | None = None, *, via: str = "rest", transport=None) -> dict:
    """via "rest": the connector's REST routes. via "mcp": the official WordPress MCP Adapter
    (WordPress 6.9+); an approval key only this tool knows is set on the site so that no other
    MCP client (e.g. an AI assistant on the same MCP server) can write without the queue."""
    import secrets

    from .adapters import AdapterError
    from .adapters.wordpress import WordPressAdapter

    if via not in ("rest", "mcp"):
        raise SetupError("Choose how to publish: 'mcp' (WordPress MCP Adapter) or 'rest' (Connector REST).")
    site = sites.get_site(conn, name)
    api = (api_base or site["base_url"].rstrip("/") + "/wp-json").rstrip("/")
    parts = urlsplit(api)
    if parts.scheme != "https" and (parts.hostname or "") not in ("localhost", "127.0.0.1", "::1"):
        raise SetupError(f"{api} is not https: the application password would travel unencrypted. Turn on HTTPS "
                         "for the site first (most hosts offer a free certificate).")
    password = password.replace(" ", "")  # WordPress shows it in groups of four
    if not username.strip() or len(password) < 16:
        raise SetupError("Enter the WordPress username and the application password (24 letters, from Users → Profile).")
    config = {"adapter": "wordpress", "api_base": api, "username": username.strip(), "keyring_ref": f"wp:{name}",
              "via": via, "mcp_key_ref": f"wp-mcp-key:{name}" if via == "mcp" else None}
    key = None
    try:
        rest = WordPressAdapter({**config, "via": "rest"}, password=password, transport=transport)
        info = rest.info()
        if via == "mcp":
            if _version(info.get("connector")) < MCP_CONNECTOR_VERSION:
                raise SetupError(f"The SEO Command Center Connector on this site is version {info.get('connector') or '?'}; "
                                 "publishing through the WordPress MCP Adapter needs 0.3.0 or newer. Download the plugin "
                                 "again (button above), then in WordPress: Plugins → Add New → Upload Plugin → Replace "
                                 "current with uploaded. Or choose Connector REST, which works with this version.")
            key = secrets.token_urlsafe(32)
            mcp = WordPressAdapter(config, password=password, transport=transport, approval_key=key)
            try:
                mcp.check_mcp()  # session + our abilities are discoverable, before anything changes on the site
                rest.set_approval_key(key)
            finally:
                mcp.mcp.close()
    except AdapterError as exc:
        raise SetupError(str(exc)) from None
    vault.put(config["keyring_ref"], password)
    if key:
        vault.put(config["mcp_key_ref"], key)
    sites.update_config(conn, name, **config)  # keeps blog, NAP and IndexNow settings; None drops mcp_key_ref
    with conn:
        conn.execute("""INSERT INTO connections (provider, account, keyring_ref, scopes) VALUES ('wordpress', ?, ?, ?)
                        ON CONFLICT (provider, account) DO UPDATE SET keyring_ref = excluded.keyring_ref""",
                     (name, config["keyring_ref"], f"user:{config['username']}"))
    roles = info.get("roles") or []
    return {"wordpress": info.get("wordpress"), "user": info.get("user"), "roles": roles,
            "seo_backend": info.get("seo_backend"), "connector": info.get("connector"), "via": via,
            "warning": ("This user is an Administrator. Use a separate Editor account so a leaked password "
                        "cannot change site settings.") if "administrator" in roles else None}


def connect_git(conn: sqlite3.Connection, name: str, repo: str, *, branch: str = "main", push: bool = False,
                routes: list[dict] | None = None) -> dict:
    from .adapters import AdapterError
    from .adapters.git_repo import GitRepoAdapter

    routes = routes or [{"dir": "src/content/pages", "url": "/{slug}/"}, {"dir": "src/content/blog", "url": "/blog/{slug}/"}]
    config = {"adapter": "git", "repo_path": str(Path(repo).expanduser().resolve()), "branch": branch, "push": push,
              "routes": routes}
    try:
        pages = GitRepoAdapter(config).list_pages()
    except AdapterError as exc:
        raise SetupError(str(exc)) from None
    sites.get_site(conn, name)
    sites.update_config(conn, name, **config)
    return {"repo": config["repo_path"], "pages": len(pages)}


# --------------------------------------------------------------------------- 6. keys

def set_key(which: str, value: str) -> None:
    if which not in KEYS:
        raise SetupError(f"Unknown key {which!r}.")
    value = value.strip()
    if len(value) < 10 or len(value) > 200 or any(c.isspace() for c in value):
        raise SetupError("That does not look like an API key. Copy the whole key and paste it again.")
    vault.put(KEYS[which][0], value)


# --------------------------------------------------------------------------- status and the automatic run

def _last_crawl(conn: sqlite3.Connection, site_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM crawl_runs WHERE site_id = ? AND status = 'done' ORDER BY id DESC LIMIT 1",
                        (site_id,)).fetchone()


def status(conn: sqlite3.Connection, name: str | None = None, *, check_task: bool = True) -> dict:
    """Every setup step with its state: done, needs_you, todo (runs automatically), waiting (after an
    earlier step), optional, working."""
    from . import notify, watch

    rows = sites.list_sites(conn)
    site = next((r for r in rows if r["name"] == name), rows[0] if rows else None)
    steps: list[dict] = []

    def step(id_: str, title: str, state: str, detail: str = "", **extra) -> None:
        steps.append({"id": id_, "title": title, "state": state, "detail": detail, **extra})

    if site is None:
        step("site", "Your website", "needs_you", "Type your website's address to start.")
    else:
        step("site", "Your website", "done", f"{site['base_url']} ({'WordPress' if site['kind'] == 'wordpress' else 'website'})")
        crawl = _last_crawl(conn, site["id"])
        step("crawl", "First check-up", "done" if crawl else "todo",
             f"{crawl['pages_crawled']} pages checked {crawl['finished_at'][:10]}" if crawl else "Reads every page and lists what to fix.")

    has_token = bool(vault.get(gsc.KEYRING_REF))
    has_client = bool(gsc.client_config()) or has_token
    found = [str(p) for p in find_client_files()] if not has_client else []
    step("google_file", "Google connection file", "done" if has_client else "needs_you",
         "Saved on this PC." if has_client else
         ("Found on this PC: it will be used automatically." if found else
          "One-time, about 5 minutes in Google Cloud. Follow the steps, then add the file here."),
         found=found, links=GOOGLE_LINKS)
    signin = signin_state()
    if not has_token:
        st = "working" if signin["state"] == "waiting" else ("needs_you" if has_client else "waiting")
        step("google_signin", "Sign in with Google", st,
             signin["error"] or ("Google asks you to allow Search Console access. Only you can approve that."
                                 if has_client else "After the step above."))
    elif not gsc.can_manage():
        step("google_signin", "Sign in with Google", "needs_you" if signin["state"] != "waiting" else "working",
             "Connected for reading. Sign in once more so setup can add your site and sitemap to Search Console.")
    else:
        step("google_signin", "Sign in with Google", "done", "Connected.")

    if site is not None:
        from . import launch

        cfg = _config(site)
        pending = cfg.get("gsc_verification") or {}
        google = "todo" if has_token else "waiting"  # Google steps run automatically once signed in
        after = "" if has_token else "After you sign in with Google. "
        if launch.preview_for(site):  # Launch Mode: Google cannot see a site that has no domain yet
            google, after = "waiting", "After launch (see the Launch screen). "
        if site["gsc_property"]:
            step("search_console", "Search Console", "done", f"Linked to {site['gsc_property']}.")
        elif pending.get("token") and not pending.get("verified_at"):
            step("search_console", "Search Console", "needs_you",
                 "Google needs proof that the site is yours. Approve adding Google's ownership tag.",
                 method=pending["method"], token=pending["token"],
                 automatic=cfg.get("adapter") in ("wordpress", "git"))
        else:
            step("search_console", "Search Console", google, after + "Finds your site in Search Console, or adds it.")
        sm = cfg.get("gsc_sitemap")
        step("sitemap", "Sitemap sent to Google", "done" if sm else google,
             f"{sm['url']} sent {sm['submitted_at'][:10]}" if sm else after + "Tells Google about every page.")
        data_until = conn.execute("SELECT MAX(date) FROM gsc_metrics WHERE site_id = ?", (site["id"],)).fetchone()[0]
        step("gsc_data", "Search data", "done" if data_until else google,
             f"Google data until {data_until}." if data_until else
             after + "Clicks and searches from Google. A newly added site gets data after a few days.")
        adapter = cfg.get("adapter")
        step("publishing", "Publishing connection", "done" if adapter else "optional",
             {"wordpress": f"WordPress, as {cfg.get('username')}, "
                           + ("through the WordPress MCP Adapter." if cfg.get("via") == "mcp" else "through the connector's REST API."),
              "git": f"Git folder {cfg.get('repo_path')}."}.get(adapter or "",
             "Needed only to publish approved fixes from the tool. " +
             ("Install the connector plugin, then paste an application password."
              if site["kind"] == "wordpress" else "Point it at the site's Git folder.")),
             platform=site["kind"], via=(cfg.get("via") or "rest") if adapter == "wordpress" else None)

    task = watch.scheduled_task() if check_task else {"installed": None}
    step("nightly", "Runs every night", "done" if task.get("installed") else "todo",
         f"Windows task installed{', next run ' + task['next_run_time'] if task.get('next_run_time') else ''}."
         if task.get("installed") else "A Windows task checks the site at 3 am, even when the app is closed.")
    step("notifications", "Notifications", "done" if notify.enabled() else "optional",
         "On: you hear from it only when something needs you." if notify.enabled() else "Off.")
    keys = {k: bool(vault.get(ref)) for k, (ref, _) in KEYS.items()}
    step("keys", "Free data keys", "done" if all(keys.values()) else "optional",
         "Real-visitor speed data, link strength, backlinks from Bing, and your Google Business Profile and reviews "
         "(Places: free amount, but Google wants a billing card). Optional.", keys=keys, links=KEY_LINKS)

    needs = [s for s in steps if s["state"] == "needs_you"]
    return {"site": site["name"] if site else None, "steps": steps, "run": run_state(),
            "next": needs[0]["id"] if needs else None,
            "complete": all(s["state"] in ("done", "optional") for s in steps)}


_run: dict = {"state": "idle", "log": [], "started_at": None, "finished_at": None, "site": None}
_run_lock = threading.Lock()


def run_state() -> dict:
    return {**_run, "log": list(_run["log"])}


def run_auto(conn: sqlite3.Connection, name: str, *, log=None, crawl_pages: int = 500, install_task: bool = True,
             session_factory=None) -> list[dict]:
    """Do every step that needs no new input from the owner. Never stops on one failure."""
    import asyncio

    from . import checks, launch, watch
    from .store import save_crawl

    out: list[dict] = []

    def note(step: str, ok: bool | None, message: str) -> None:
        out.append({"step": step, "ok": ok, "message": message, "at": utcnow()})
        if log:
            log(out[-1])

    site = sites.get_site(conn, name)
    try:  # 1. first check-up
        if _last_crawl(conn, site["id"]) is None:
            note("crawl", None, "Reading your pages (a few minutes for a big site)…")
            launch.ensure_preview_running(site, conn)
            started = utcnow()
            result = asyncio.run(launch.make_crawler(site, max_pages=crawl_pages).run())
            if not sites.exists(conn, site["id"]):  # removed by the owner while it was being read
                note("crawl", None, "The site was removed, so setup stopped.")
                return out
            cid = save_crawl(conn, site["id"], result, started_at=started, max_pages=crawl_pages)
            summary = checks.run_audit(conn, site["id"], cid)
            note("crawl", True, f"Checked {len(result.pages)} pages; {summary.get('open', summary.get('total', '?'))} things to look at.")
        else:
            note("crawl", True, "Already checked.")
    except Exception as exc:
        note("crawl", False, f"The check-up failed: {exc}")

    try:  # 2. Google client file already on this PC
        got = auto_import_client()
        if got:
            note("google_file", True, f"Found and saved the Google connection file ({Path(got['file']).name}).")
    except Exception as exc:
        note("google_file", False, str(exc))

    session = None
    if launch.preview_for(site):
        note("search_console", None, "Search Console waits until the site is live on its domain (Launch screen).")
    elif vault.get(gsc.KEYRING_REF):
        try:
            session = (session_factory or gsc.authorized_session)()
        except Exception as exc:
            note("google_signin", False, f"Google connection did not work: {exc}. Sign in with Google again.")
    if session is not None:
        site = sites.get_site(conn, name)
        try:  # 3. Search Console property
            if not site["gsc_property"]:
                res = link_property(conn, name, session=session)
                if res["status"] == "linked":
                    note("search_console", True, f"Found your site in Search Console ({res['property']}) and linked it.")
                elif gsc.can_manage():
                    code = verification_code(conn, name, session=session)
                    note("search_console", None, "Your site is not in Search Console yet. Approve adding Google's ownership "
                                                 "tag" + ("" if code["automatic"] else " (or add it by hand)") + " to continue.")
                else:
                    note("search_console", None, "Your site is not in Search Console yet. Sign in with Google again so "
                                                 "setup may add it.")
        except Exception as exc:
            note("search_console", False, str(exc))
        site = sites.get_site(conn, name)
        if site["gsc_property"] and not _config(site).get("gsc_sitemap") and gsc.can_manage():
            try:  # 4. sitemap
                res = submit_sitemap(conn, name, session=session)
                note("sitemap", True if res["submitted"] else None, f"Sent {res['submitted']} to Google." if res["submitted"] else res["note"])
            except Exception as exc:
                note("sitemap", False, str(exc))
        if site["gsc_property"]:
            try:  # 5. first data
                res = gsc.pull(conn, site, days=gsc.HISTORY_DAYS, session=session)
                sites.update_config(conn, name, gsc_backfill=utcnow())
                note("gsc_data", True, f"Downloaded Google search data ({res['page_rows']} page-days)."
                     if res["page_rows"] else "Connected. Google has no search data for this site yet (normal for a new site).")
            except Exception as exc:
                note("gsc_data", False, f"Could not download search data: {exc}")

    if install_task:
        try:  # 6. nightly task
            if not watch.scheduled_task().get("installed"):
                watch.install_task()
                note("nightly", True, "Installed the nightly task (3 am).")
        except Exception as exc:
            note("nightly", False, f"Could not install the nightly task: {exc}")
    audit.log(conn, "setup.auto", site_id=site["id"], detail={"steps": [(o["step"], o["ok"]) for o in out]})
    return out


def start_auto(name: str, **kw) -> dict:
    """run_auto in the background; the Setup screen polls run_state()."""
    with _run_lock:
        if _run["state"] == "running":
            return run_state()
        _run.update(state="running", log=[], started_at=utcnow(), finished_at=None, site=name)

    def work() -> None:
        from . import db

        conn = db.connect()
        try:
            run_auto(conn, name, log=lambda e: _run["log"].append(e), **kw)
            _run["state"] = "done"
        except Exception as exc:
            _run["log"].append({"step": "setup", "ok": False, "message": f"{type(exc).__name__}: {exc}", "at": utcnow()})
            _run["state"] = "failed"
        finally:
            _run["finished_at"] = utcnow()
            conn.close()

    threading.Thread(target=work, name="scc-setup", daemon=True).start()
    time.sleep(0.05)
    return run_state()
