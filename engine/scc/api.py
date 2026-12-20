"""Local HTTP API + dashboard for the approval queue (`seo ui`).

Security model (this API holds the approve button, so it must be reachable only by the user):
- binds to 127.0.0.1 only;
- every /api call needs the X-SCC-Token header, a random secret created at start-up and
  handed to the browser in the URL fragment (never sent to the server in a URL, never logged);
  a custom header also forces a CORS preflight, which this API never grants, so other web
  pages open in the user's browser cannot call it;
- the Host header must be localhost/127.0.0.1 (blocks DNS-rebinding).
The MCP server never gets this token: AI agents cannot approve or publish.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import __version__, checks, db, launch, paid, proposals as P, report, sites
from .adapters import AdapterError
from .config import utcnow
from .store import save_crawl

UI_DIR = Path(__file__).parent / "ui"
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = db.connect()
    try:
        yield conn
    finally:
        conn.close()


class ApproveBody(BaseModel):
    edited_value: Any = None
    typed_confirmation: str | None = None
    publish: bool = False


class RejectBody(BaseModel):
    reason: str


def _publish_adapter(site) -> str | None:
    """How approved changes reach the website: 'git', 'wordpress', or None (not connected: drafts only)."""
    kind = json.loads(site["config"] or "{}").get("adapter")
    return kind if kind in ("git", "wordpress") else None


def claude_account() -> str:
    """Which account Claude Code runs on: 'api_key' (ANTHROPIC_API_KEY set: billed per use by Anthropic) or 'login'
    (the Claude Code login on this PC: counts against that Claude plan)."""
    return "api_key" if os.environ.get("ANTHROPIC_API_KEY", "").strip() else "login"


class BusinessBody(BaseModel):
    fields: dict[str, str | None] = {}
    document: str | None = None  # the whole profile document; None leaves it as it is


class DesignScoreBody(BaseModel):
    score: int | None = None  # 0-100; None clears it (the next design review grades again)
    note: str = ""
    rewrite: bool = True      # client audits: write the PDF again with it (no new crawl or review)


class AreaScoreBody(BaseModel):
    area: Literal["seo", "performance", "ux", "conversion", "accessibility"]
    score: int | None = None  # 0-100; None removes it (the measured score is used again)
    note: str = ""
    rewrite: bool = True


class MarketingBody(BaseModel):
    skill: str
    request: str
    engine: Literal["local", "claude"] = "local"  # local: Ollama on this PC (free, default); claude: optional


class MoveBody(BaseModel):
    keys: bool = True  # include the saved keys (Google connection file, add-on API keys, WordPress passwords)


class ClientAuditBody(BaseModel):
    address: str = ""
    pages: int = 500
    design_review: bool = True  # False: no design review (same as review "none")
    review: Literal["local", "claude", "none"] = "local"  # local: Ollama on this PC (free); claude: the owner's plan
    review_only: bool = False  # keep the last crawl and screenshots; only review the design again and rewrite
    speed: int = 3  # key pages speed-tested on a phone (0: none)
    pdf: bool = True

    def reviewer(self) -> str:
        return self.review if self.design_review else "none"


class FixBody(BaseModel):
    refs: list[str] = []
    use_claude: bool = True  # False: rules only (no AI)
    drafts_ok: bool = False  # the owner agreed: the site is not connected, so fixes can only be drafts


class CrawlBody(BaseModel):
    background: bool = False  # the dashboard: run as a job (it survives changing screens)
    max_pages: int = 500
    visual: bool = True  # also take phone/desktop screenshots for the UI/UX review (background)
    design_review: bool = True  # then Claude Code reviews them, when installed (the owner's Claude account; the UI says so)


class UrlsBody(BaseModel):
    urls: list[str]


class SpeedBody(BaseModel):
    urls: list[str] | None = None
    limit: int = 5
    device: str = "mobile"
    background: bool = False  # the dashboard: start it and come back for progress (it survives changing screens)


class VisualBody(BaseModel):
    urls: list[str] | None = None
    max_pages: int = 8
    reviewer: Literal["local", "claude"] = "local"  # the design review after the screenshots: free first
    design_review: bool = True  # Claude Code looks at the screenshots, when installed (the owner's Claude account)


class UploadBody(BaseModel):
    filename: str
    content_b64: str          # the file, base64-encoded (the dashboard reads it with FileReader)


class ReportBody(BaseModel):
    days: int = 28
    pdf: bool = True
    background: bool = False


class AuditReportBody(BaseModel):
    background: bool = False
    pdf: bool = True
    pages: int = 10
    read_pages: bool = False
    visual: bool = True
    design_review: bool = True  # Claude Code reviews the screenshots, when installed (the owner's Claude account)


class CapBody(BaseModel):
    usd: float


class NotifyBody(BaseModel):
    on: bool


class ValueBody(BaseModel):
    conversion_rate: float  # 0.02 = 2% of visitors become customers
    customer_value: float
    currency: str = "USD"


class SetupSiteBody(BaseModel):
    address: str


class BrandTermsBody(BaseModel):
    terms: list[str]


class ProspectBody(BaseModel):
    url: str
    name: str = ""
    city: str = ""
    speed: bool = True
    background: bool = False  # the dashboard: run as a job (it survives changing screens)


class ProspectStatusBody(BaseModel):
    status: str
    notes: str | None = None


class AgencyBody(BaseModel):
    name: str | None = None
    sender: str | None = None
    email: str | None = None
    website: str | None = None
    phone: str | None = None
    address: str | None = None
    services: list[str] | None = None


class RedirectPlanBody(BaseModel):
    old_urls: list[str]


class LostUrlsBody(BaseModel):
    paths: list[str]


class AddonKeyBody(BaseModel):
    key: str


class AddonCapBody(BaseModel):
    usd: float


class AiSettingsBody(BaseModel):
    model: str | None = None
    drafts: bool | None = None
    visibility_engines: list[str] | None = None


class IdeasPaidBody(BaseModel):
    seeds: list[str]
    country: str = "us"
    lang: str = "en"
    limit: int = 300


class MapsGridBody(BaseModel):
    keywords: list[str]
    lat: float
    lng: float
    spacing_km: float = 1.0


class LaunchStartBody(BaseModel):
    address: str
    preview_url: str
    name: str | None = None


class LaunchPreviewBody(BaseModel):
    preview_url: str


class LaunchLiveBody(BaseModel):
    date: str | None = None


class SetupClientBody(BaseModel):
    path: str | None = None
    content_b64: str | None = None


class SetupKeyBody(BaseModel):
    which: str
    value: str


class SetupWpBody(BaseModel):
    username: str
    password: str
    api_base: str | None = None
    via: str = "rest"  # "mcp": through the official WordPress MCP Adapter


class SetupGitBody(BaseModel):
    repo: str
    branch: str = "main"
    push: bool = False


class MetricsBody(BaseModel):
    keywords: list[str]
    country: str = "us"
    lang: str = "en"


class PromptBody(BaseModel):
    prompt: str


class AnswerBody(BaseModel):
    prompt: str
    engine: str
    answer: str
    sources: list[str] = []


class TrackBody(BaseModel):
    query: str
    target_url: str | None = None


class BatchBody(BaseModel):
    ids: list[int] | None = None  # the low-risk proposals the owner saw on screen


def create_app(token: str | None = None, *, ui_dir: Path = UI_DIR, actor: str | None = None) -> FastAPI:
    token = token or secrets.token_urlsafe(32)
    actor = actor or P.human()
    app = FastAPI(title="SEO Command Center", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.token = token

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "forbidden host"}, status_code=403)
        if request.url.path.startswith("/api/"):
            given = request.headers.get("x-scc-token", "")
            if not hmac.compare_digest(given, token):
                return JSONResponse({"detail": "missing or wrong token"}, status_code=401)
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        return response

    def site_or_404(conn, name: str):
        try:
            return sites.get_site(conn, name)
        except sites.SiteNotFound:
            raise HTTPException(404, f"no site named {name!r}") from None

    def proposal_or_404(conn, pid: int):
        try:
            return P._get(conn, pid)
        except P.ProposalError as exc:
            raise HTTPException(404, str(exc)) from None

    def proposal_view(conn, row) -> dict:
        d = P.as_dict(row)
        d["site"] = conn.execute("SELECT name FROM sites WHERE id = ?", (row["site_id"],)).fetchone()["name"]
        d["history"] = P.history(conn, row["id"])
        if row["status"] in ("published", "measured", "rolled_back"):
            from . import verify

            d["receipt"] = verify.receipt(row)
        d["confirmation_phrase"] = P.confirmation_phrase(row) if row["risk"] == "high" else None
        if d["issue_id"]:
            issue = conn.execute("SELECT code FROM issues WHERE id = ?", (d["issue_id"],)).fetchone()
            c = checks.CATALOG.get(issue["code"]) if issue else None
            d["issue"] = {"code": issue["code"], "title": c.title, "fix": c.fix} if c else None
        return d

    # ------------------------------------------------------------------ read

    @app.get("/api/health")
    def health() -> dict:
        from . import demo

        return {"ok": True, "version": __version__, "actor": actor, "demo": demo.info()}

    @app.get("/api/sites")
    def list_sites() -> dict:
        with _db() as conn:
            out = []
            for s in sites.list_sites(conn):
                crawl = checks.latest_crawl(conn, s["id"])
                counts = checks.counts(checks.open_issues(conn, s["id"]))
                pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE site_id = ? AND status = 'pending'",
                                       (s["id"],)).fetchone()[0]
                cfg = json.loads(s["config"] or "{}")
                out.append({"name": s["name"], "url": s["base_url"], "kind": s["kind"],
                            "gsc_property": s["gsc_property"], "publishing": cfg.get("adapter"),
                            "last_crawl": crawl["finished_at"] if crawl else None,
                            "pages": crawl["pages_crawled"] if crawl else 0,
                            "issues": counts, "pending_proposals": pending})
        return {"sites": out}

    @app.get("/api/sites/{name}/issues")
    def site_issues(name: str, severity: str | None = None, discipline: str | None = None) -> dict:
        with _db() as conn:
            site = site_or_404(conn, name)
            issues = checks.open_issues(conn, site["id"], severity=severity, discipline=discipline)
            inv = report.inventory(conn, site["id"])
        return {"counts": checks.counts(issues), "groups": checks.grouped(issues, max_urls=200),
                "crawl": inv["crawl"] and {k: inv["crawl"][k] for k in
                                           ("crawl_id", "finished_at", "pages_fetched", "status",
                                            "html_pages", "indexable_pages", "truncated", "robots_status")},
                "gsc": inv["gsc"] and {k: inv["gsc"][k] for k in ("start", "end", "clicks", "impressions")}}

    @app.get("/api/sites/{name}/overview")
    def site_overview(name: str) -> dict:
        from . import insights

        with _db() as conn:
            return insights.overview(conn, site_or_404(conn, name))

    @app.get("/api/sites/{name}/audit")
    def site_audit(name: str) -> dict:
        with _db() as conn:
            site = site_or_404(conn, name)
            return {"whats_new": checks.whats_new(conn, site["id"]), "trends": checks.trends(conn, site["id"])}

    @app.get("/api/sites/{name}/keywords")
    def site_keywords(name: str, days: int = 28) -> dict:
        from . import insights

        with _db() as conn:
            site = site_or_404(conn, name)
            rows = insights.keywords(conn, site["id"], days=max(7, min(days, 180)))
            return {"keywords": rows, "bands": insights.position_bands(rows),
                    "periods": insights.gsc_periods(conn, site["id"], days=max(7, min(days, 180)))}

    @app.get("/api/sites/{name}/search-breakdown")
    def search_breakdown(name: str, days: int = 28) -> dict:
        from . import keywords as K

        days = max(7, min(days, 180))
        with _db() as conn:
            site = site_or_404(conn, name)
            return {"countries": K.breakdown(conn, site["id"], "country", days),
                    "devices": K.breakdown(conn, site["id"], "device", days)}

    @app.get("/api/sites/{name}/rank-tracker")
    def rank_tracker(name: str, days: int = 90) -> dict:
        from . import keywords as K

        with _db() as conn:
            site = site_or_404(conn, name)
            return {**K.rank_tracker(conn, site["id"], max(14, min(days, 480))),
                    "suggestions": K.suggestions(conn, site["id"])}

    @app.post("/api/sites/{name}/rank-tracker")
    def track_keyword(name: str, body: TrackBody) -> dict:
        from . import keywords as K

        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return K.track(conn, site["id"], body.query, body.target_url, actor=actor)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.delete("/api/sites/{name}/rank-tracker")
    def untrack_keyword(name: str, query: str) -> dict:
        from . import keywords as K

        with _db() as conn:
            site = site_or_404(conn, name)
            return {"removed": K.untrack(conn, site["id"], query, actor=actor)}

    @app.get("/api/system")
    def system_health() -> dict:
        from . import notify, watch

        with _db() as conn:
            return {**watch.health(conn), "notifications": notify.enabled()}

    @app.post("/api/system/notifications")
    def system_notifications(body: NotifyBody) -> dict:
        from . import notify

        notify.set_enabled(body.on)
        return {"notifications": notify.enabled()}

    @app.post("/api/system/notifications/test")
    def system_notifications_test() -> dict:
        from . import notify

        return {"sent": notify.send("SEO Command Center",
                                    "Notifications work. You'll hear from it when changes wait for your approval.", force=True)}

    @app.post("/api/system/run")
    def system_run() -> dict:
        """Start the nightly job now, in the background (the System screen polls for the result)."""
        import threading

        from . import watch

        if watch.running():
            raise HTTPException(409, "A run is already in progress.")

        def work() -> None:
            with _db() as c:
                try:
                    watch.run_nightly(c, trigger="manual", log=lambda m: None)
                except Exception:  # recorded in job_runs
                    pass

        threading.Thread(target=work, name="scc-nightly", daemon=True).start()
        return {"started": True}

    # ------------------------------------------------------------------ setup assistant
    # Dashboard only: the MCP server has no setup tools, so an AI cannot sign in, verify or change settings.

    def job_call(fn, *args, **kw):
        """Start a background job; 'already running' becomes a 409 the screen can show."""
        from . import background

        try:
            return fn(*args, **kw)
        except background.JobRunning as exc:
            raise HTTPException(409, str(exc)) from None

    def setup_call(fn, *args, **kw):
        from . import gsc, setup

        try:
            return fn(*args, **kw)
        except (setup.SetupError, gsc.GSCError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, str(exc)) from None
        except sites.SiteNotFound:
            raise HTTPException(404, "unknown site") from None

    # ------------------------------------------------------------------ Search Console analyses

    @app.get("/api/sites/{name}/changes")
    def page_changes(name: str, before: int | None = None, after: int | None = None) -> dict:
        from . import drift

        with _db() as conn:
            try:
                return drift.compare(conn, site_or_404(conn, name), before_id=before, after_id=after)
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from None

    @app.get("/api/sites/{name}/traffic")
    def traffic(name: str) -> dict:
        from . import trends

        with _db() as conn:
            return trends.report(conn, site_or_404(conn, name))

    @app.get("/api/sites/{name}/traffic/drop")
    def traffic_drop(name: str, since: str | None = None) -> dict:
        from . import trends

        with _db() as conn:
            try:
                return trends.diagnose_drop(conn, site_or_404(conn, name), since=since)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.post("/api/sites/{name}/brand-terms")
    def brand_terms(name: str, body: BrandTermsBody) -> dict:
        from . import trends

        with _db() as conn:
            site_or_404(conn, name)
            try:
                trends.set_brand_terms(conn, name, body.terms)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None
            return trends.brand_split(conn, sites.get_site(conn, name))

    # ------------------------------------------------------------------ Prospect Snapshot

    @app.get("/api/prospects")
    def prospects_list() -> dict:
        from . import prospect

        with _db() as conn:
            return {"prospects": prospect.list_(conn), "agency": prospect.agency(), "statuses": list(prospect.STATUSES)}

    @app.post("/api/prospects")
    def prospects_check(body: ProspectBody) -> dict:
        from . import background, prospect

        if body.background:
            address = body.url.strip()
            if not address:
                raise HTTPException(422, "Type the website address.")

            def work(progress) -> dict:
                progress(f"Checking {address}")
                snap = prospect.check(address, name=body.name, city=body.city, speed_test=body.speed)
                progress("Writing the one-page report")
                with _db() as c:
                    saved = prospect.save(c, snap)
                return {"id": saved.get("id"), "domain": snap.get("domain"), "pdf_path": saved.get("pdf_path")}
            return {"started": True, "job": job_call(background.start, "prospect", address.lower(), work,
                                                     label=f"Prospect check: {address}")}
        try:
            snap = prospect.check(body.url, name=body.name, city=body.city, speed_test=body.speed)
        except prospect.ProspectError as exc:
            raise HTTPException(422, str(exc)) from None
        with _db() as conn:
            return prospect.save(conn, snap)

    @app.get("/api/prospects/{pid}")
    def prospects_get(pid: int) -> dict:
        from . import prospect

        with _db() as conn:
            try:
                return prospect.get(conn, pid)
            except prospect.ProspectError as exc:
                raise HTTPException(404, str(exc)) from None

    @app.post("/api/prospects/{pid}/status")
    def prospects_status(pid: int, body: ProspectStatusBody) -> dict:
        from . import prospect

        with _db() as conn:
            try:
                prospect.set_status(conn, pid, body.status, body.notes)
                return prospect.get(conn, pid)
            except prospect.ProspectError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.get("/api/prospects/{pid}/report")
    def prospects_report(pid: int, pdf: bool = False):
        from . import prospect

        with _db() as conn:
            try:
                p = prospect.get(conn, pid)
            except prospect.ProspectError as exc:
                raise HTTPException(404, str(exc)) from None
        path = p.get("pdf_path") if pdf else p.get("report_path")
        if not path or not Path(path).exists():
            raise HTTPException(404, "report file not found")
        return FileResponse(path, filename=Path(path).name)

    @app.post("/api/agency")
    def agency_set(body: AgencyBody) -> dict:
        from . import prospect

        try:
            return prospect.set_agency(**body.model_dump())
        except prospect.ProspectError as exc:
            raise HTTPException(422, str(exc)) from None

    # ------------------------------------------------------------------ paid add-ons

    def addon_call(fn, *args, **kw):
        from . import addons, ai

        try:
            return fn(*args, **kw)
        except (addons.AddonError, ai.AIError, paid.PaidError) as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/addons")
    def addons_list() -> dict:
        from . import addons

        with _db() as conn:
            return {"addons": addons.status(conn)}

    @app.post("/api/addons/{addon_id}/key")
    def addons_key(addon_id: str, body: AddonKeyBody) -> dict:
        from . import addons

        with _db() as conn:
            addon_call(addons.connect, conn, addon_id, body.key, actor=actor)
            return {"addons": addons.status(conn)}

    @app.delete("/api/addons/{addon_id}/key")
    def addons_disconnect(addon_id: str) -> dict:
        from . import addons

        with _db() as conn:
            addon_call(addons.disconnect, conn, addon_id, actor=actor)
            return {"addons": addons.status(conn)}

    @app.post("/api/addons/{addon_id}/cap")
    def addons_cap(addon_id: str, body: AddonCapBody) -> dict:
        from . import addons

        with _db() as conn:
            addon_call(addons.set_cap, conn, addon_id, body.usd, actor=actor)
            return {"addons": addons.status(conn)}

    @app.post("/api/addons/{addon_id}/test")
    def addons_test(addon_id: str) -> dict:
        from . import addons

        with _db() as conn:
            try:
                return addons.test(conn, addon_id)
            except Exception as exc:  # report any failure as a message, not a crash
                raise HTTPException(422, f"Test failed: {exc}") from None

    @app.post("/api/addons/ai/settings")
    def addons_ai_settings(body: AiSettingsBody) -> dict:
        from . import ai, addons

        addon_call(ai.set_settings, model=body.model, drafts=body.drafts, visibility_engines=body.visibility_engines)
        with _db() as conn:
            return {"addons": addons.status(conn)}

    @app.post("/api/sites/{name}/addons/ai-checks")
    def addons_ai_checks(name: str) -> dict:
        from . import ai

        with _db() as conn:
            return addon_call(ai.run_checks, conn, site_or_404(conn, name), actor=actor)

    @app.get("/api/sites/{name}/paid-ranks")
    def paid_ranks(name: str) -> dict:
        from . import dfs

        with _db() as conn:
            site = site_or_404(conn, name)
            return {**dfs.ranks(conn, site), "maps": dfs.maps_report(conn, site),
                    "pending": conn.execute("SELECT COUNT(*) FROM paid_tasks WHERE site_id = ? AND collected_at IS NULL",
                                            (site["id"],)).fetchone()[0]}

    @app.post("/api/sites/{name}/paid-ranks/start")
    def paid_ranks_start(name: str) -> dict:
        from . import dfs

        with _db() as conn:
            return addon_call(dfs.post_rank_tasks, conn, site_or_404(conn, name), actor=actor)

    @app.post("/api/sites/{name}/paid-ranks/collect")
    def paid_ranks_collect(name: str) -> dict:
        from . import dfs

        with _db() as conn:
            site_or_404(conn, name)
            return addon_call(dfs.collect, conn, actor=actor)

    @app.post("/api/sites/{name}/maps-grid")
    def maps_grid(name: str, body: MapsGridBody) -> dict:
        from . import dfs

        with _db() as conn:
            site = site_or_404(conn, name)
            sites.update_config(conn, name, paid={**(json.loads(site["config"] or "{}").get("paid") or {}),
                                                  "maps_grid": {"keywords": body.keywords[:5], "lat": body.lat,
                                                                "lng": body.lng, "spacing_km": body.spacing_km}})
            site = sites.get_site(conn, name)
            return {"posted": [addon_call(dfs.post_maps_grid, conn, site, kw, lat=body.lat, lng=body.lng,
                                          spacing_km=body.spacing_km, actor=actor) for kw in body.keywords[:5]]}

    @app.post("/api/sites/{name}/keyword-ideas-paid")
    def ideas_paid(name: str, body: IdeasPaidBody) -> dict:
        from . import dfs

        with _db() as conn:
            site = site_or_404(conn, name)
            return {"ideas": addon_call(dfs.keyword_ideas, conn, site, body.seeds, country=body.country, lang=body.lang,
                                        limit=max(10, min(body.limit, 1000)), actor=actor)}

    @app.post("/api/sites/{name}/llm-mentions")
    def llm_mentions(name: str, platform: str = "chat_gpt") -> dict:
        from . import dfs

        if platform not in ("chat_gpt", "google"):
            raise HTTPException(422, "platform must be chat_gpt or google")
        with _db() as conn:
            return addon_call(dfs.llm_mentions, conn, site_or_404(conn, name), platform=platform, actor=actor)

    # ------------------------------------------------------------------ Launch Mode

    def launch_call(fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except launch.LaunchError as exc:
            raise HTTPException(422, str(exc)) from None
        except sites.SiteNotFound:
            raise HTTPException(404, "unknown site") from None

    @app.get("/api/sites/{name}/redirect-plan")
    def redirect_plan(name: str) -> dict:
        from . import migrate

        with _db() as conn:
            return migrate.plan(conn, site_or_404(conn, name))

    @app.post("/api/sites/{name}/redirect-plan/propose")
    def redirect_plan_propose(name: str, body: RedirectPlanBody) -> dict:
        from . import migrate

        with _db() as conn:
            site = site_or_404(conn, name)
            items = [i for i in migrate.plan(conn, site)["items"] if i["old"] in set(body.old_urls) and i["target"]]
            try:
                ids = migrate.propose(conn, site, items, created_by=actor)
            except P.ProposalError as exc:
                raise HTTPException(422, str(exc)) from None
            return {"proposed": ids}

    @app.get("/api/sites/{name}/lost-urls")
    def lost_urls(name: str) -> dict:
        from . import wayback

        with _db() as conn:
            site = site_or_404(conn, name)
        return wayback.status(site["name"])

    @app.post("/api/sites/{name}/lost-urls/check")
    def lost_urls_check(name: str) -> dict:
        from . import wayback

        with _db() as conn:
            site = site_or_404(conn, name)
        return {"started": wayback.check_in_background(site["name"])}

    @app.post("/api/sites/{name}/lost-urls/propose")
    def lost_urls_propose(name: str, body: LostUrlsBody) -> dict:
        from . import wayback

        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                ids = wayback.propose(conn, site, body.paths, created_by=actor)
            except P.ProposalError as exc:
                raise HTTPException(422, str(exc)) from None
            return {"proposed": ids}

    @app.get("/api/sites/{name}/launch")
    def launch_overview(name: str) -> dict:
        with _db() as conn:
            site_or_404(conn, name)
            return launch.overview(conn, name)

    @app.post("/api/launch/start")
    def launch_start(body: LaunchStartBody) -> dict:
        with _db() as conn:
            return launch_call(launch.start, conn, body.address, body.preview_url, name=body.name or None)

    @app.post("/api/sites/{name}/launch/preview")
    def launch_preview(name: str, body: LaunchPreviewBody) -> dict:
        with _db() as conn:
            site_or_404(conn, name)
            launch_call(launch.set_preview, conn, name, body.preview_url)
            return launch.overview(conn, name)

    @app.post("/api/sites/{name}/launch/live")
    def launch_live(name: str, body: LaunchLiveBody) -> dict:
        with _db() as conn:
            site_or_404(conn, name)
            launch_call(launch.went_live, conn, name, body.date or None)
            return launch.overview(conn, name, probe=False)

    @app.post("/api/sites/{name}/launch/stop")
    def launch_stop(name: str) -> dict:
        with _db() as conn:
            site_or_404(conn, name)
            launch.stop(conn, name)
            return launch.overview(conn, name, probe=False)

    @app.get("/api/setup")
    def setup_status(site: str | None = None) -> dict:
        from . import setup

        with _db() as conn:
            return setup.status(conn, site)

    @app.post("/api/setup/site")
    def setup_site(body: SetupSiteBody) -> dict:
        from . import setup

        with _db() as conn:
            found = setup_call(setup.add_site, conn, body.address)
        setup.start_auto(found["name"])
        return found

    @app.delete("/api/sites/{name}")
    def site_remove(name: str) -> dict:
        with _db() as conn:
            site_or_404(conn, name)
            return sites.remove_site(conn, name)

    @app.post("/api/setup/auto")
    def setup_auto(site: str) -> dict:
        from . import setup

        with _db() as conn:
            site_or_404(conn, site)
        return setup.start_auto(site)

    @app.post("/api/setup/google/client")
    def setup_google_client(body: SetupClientBody) -> dict:
        import base64

        from . import setup

        if body.content_b64:
            try:
                raw = base64.b64decode(body.content_b64, validate=True)
            except ValueError:
                raise HTTPException(422, "the file could not be read") from None
            return setup_call(setup.import_client, content=raw)
        if body.path:
            return setup_call(setup.import_client, path=body.path)
        raise HTTPException(422, "choose the file")

    @app.post("/api/setup/google/signin")
    def setup_google_signin() -> dict:
        from . import setup

        return setup_call(setup.start_signin)

    @app.post("/api/sites/{name}/setup/verification")
    def setup_verification(name: str) -> dict:
        """Owner approved adding Google's ownership tag/file: place it (if the site is connected) and check it."""
        from . import gsc, setup

        with _db() as conn:
            site = site_or_404(conn, name)
            cfg = json.loads(site["config"] or "{}")
            if not (cfg.get("gsc_verification") or {}).get("token"):
                setup_call(setup.verification_code, conn, name)
                site = site_or_404(conn, name)
                cfg = json.loads(site["config"] or "{}")
            placed = None
            if cfg.get("adapter") in ("wordpress", "git"):
                try:
                    placed = setup_call(setup.place_verification, conn, name, approved_by=actor)
                except AdapterError as exc:
                    raise HTTPException(422, str(exc)) from None
            try:
                done = setup.finish_verification(conn, name)
            except (setup.SetupError, gsc.GSCError) as exc:
                return {"verified": False, "placed": placed, "message": str(exc)}
            try:
                sm = setup.submit_sitemap(conn, name)
            except Exception as exc:  # the property is verified either way
                sm = {"submitted": None, "note": str(exc)}
        setup.start_auto(name)  # first data pull and the remaining steps
        return {"verified": True, "placed": placed, **done, "sitemap": sm}

    @app.post("/api/sites/{name}/setup/wordpress")
    def setup_wordpress(name: str, body: SetupWpBody) -> dict:
        from . import setup

        with _db() as conn:
            site_or_404(conn, name)
            return setup_call(setup.connect_wordpress, conn, name, body.username, body.password, body.api_base,
                              via=body.via)

    @app.post("/api/sites/{name}/setup/git")
    def setup_git(name: str, body: SetupGitBody) -> dict:
        from . import setup

        with _db() as conn:
            site_or_404(conn, name)
            return setup_call(setup.connect_git, conn, name, body.repo, branch=body.branch, push=body.push)

    @app.post("/api/setup/keys")
    def setup_keys(body: SetupKeyBody) -> dict:
        from . import setup

        setup_call(setup.set_key, body.which, body.value)
        return {"saved": body.which}

    @app.get("/api/setup/wp-plugin")
    def setup_wp_plugin():
        """The WordPress connector plugin as a zip, ready for Plugins → Add New → Upload."""
        import io
        import zipfile

        from fastapi.responses import Response

        src = Path(__file__).resolve().parents[2] / "wp-connector"
        files = [p for p in src.rglob("*") if p.is_file()] if src.is_dir() else []
        if not files:
            raise HTTPException(404, "the connector plugin files are not on this PC")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in files:
                z.write(p, f"seo-command-center-connector/{p.relative_to(src).as_posix()}")
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="seo-command-center-connector.zip"'})

    @app.post("/api/setup/nightly")
    def setup_nightly() -> dict:
        from . import watch

        return {"installed": True, "detail": setup_call(watch.install_task)}

    @app.post("/api/system/move-package")
    def system_move_package(body: MoveBody) -> dict:
        """One zip (on the Desktop) with the code, the data and, when asked, the saved keys, for another PC."""
        from . import move

        try:
            with _db() as conn:
                return move.pack(keys=body.keys, conn=conn)
        except move.MoveError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/system/backup")
    def system_backup() -> dict:
        from . import watch

        with _db() as conn:
            return {"file": str(watch.backup(conn))}

    # Paid data: only the person using the dashboard can spend (there is no MCP tool for it).
    @app.get("/api/paid")
    def paid_status() -> dict:
        from . import paid

        with _db() as conn:
            return paid.budget(conn)

    @app.post("/api/paid/cap")
    def paid_cap(body: CapBody) -> dict:
        from . import paid

        with _db() as conn:
            try:
                return paid.set_cap(conn, body.usd, actor=actor)
            except paid.PaidError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.post("/api/paid/keyword-metrics")
    def paid_keyword_metrics(body: MetricsBody) -> dict:
        from . import paid

        with _db() as conn:
            try:
                return paid.keyword_metrics(conn, body.keywords[:1000], country=body.country, lang=body.lang, actor=actor)
            except paid.PaidError as exc:
                raise HTTPException(409, str(exc)) from None
            except httpx.HTTPError as exc:
                raise HTTPException(502, f"DataForSEO could not be reached ({type(exc).__name__})") from None

    @app.post("/api/sites/{name}/report")
    def make_report(name: str, body: ReportBody) -> dict:
        """Writes the HTML (and PDF) report to the reports folder and returns it for a preview."""
        from . import background, client_report

        with _db() as conn:
            site = site_or_404(conn, name)
            if not body.background:
                return client_report.save(conn, site, max(7, min(body.days, 180)), pdf=body.pdf)

        def work(progress) -> dict:
            progress("Writing the report" + (" and its PDF" if body.pdf else ""))
            with _db() as c:
                return client_report.save(c, sites.get_site(c, name), max(7, min(body.days, 180)), pdf=body.pdf)
        return {"started": True, "job": job_call(background.start, "report", name, work, site=name)}

    @app.post("/api/sites/{name}/audit-report")
    def make_audit_report(name: str, body: AuditReportBody) -> dict:
        """Writes the client-ready website audit (HTML and A4 PDF) to the reports folder; returns paths and HTML."""
        from . import audit_report, background

        with _db() as conn:
            site = site_or_404(conn, name)
            if not body.background:
                try:
                    return audit_report.save(conn, site, pdf=body.pdf, pages_limit=max(1, min(body.pages, 30)),
                                             read_live=body.read_pages, visual=body.visual,
                                             design_review=body.visual and body.design_review)
                except LookupError as exc:
                    raise HTTPException(409, str(exc)) from None

        def work(progress) -> dict:
            progress("Screenshots and design review first" if body.visual else "Writing the audit")
            with _db() as c:
                out = audit_report.save(c, sites.get_site(c, name), pdf=body.pdf,
                                        pages_limit=max(1, min(body.pages, 30)), read_live=body.read_pages,
                                        visual=body.visual, design_review=body.visual and body.design_review,
                                        say=lambda m: progress(m))
            return out
        return {"started": True, "job": job_call(background.start, "audit_report", name, work, site=name)}

    @app.post("/api/sites/{name}/handoff")
    def handoff_make(name: str) -> dict:
        """The fix list for the website builder (Markdown + JSON) from the latest crawl."""
        from . import handoff

        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return handoff.save(conn, site)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    @app.get("/api/sites/{name}/handoff/file")
    def handoff_file(name: str, fmt: Literal["md", "json"] = "md"):
        """The newest fix list for a download."""
        from . import handoff

        with _db() as conn:
            site = site_or_404(conn, name)
        path = handoff.latest(site)[fmt]
        if not path or not Path(path).exists():
            raise HTTPException(404, "No fix list yet: make one first.")
        return FileResponse(path, filename=Path(path).name)

    @app.get("/api/sites/{name}/audit-report/file")
    def audit_report_file(name: str, pdf: bool = False):
        """The newest website audit file (HTML, or PDF with ?pdf=true) for a download or preview."""
        from . import audit_report

        with _db() as conn:
            site = site_or_404(conn, name)
        path = audit_report.latest_files(site)["pdf" if pdf else "html"]
        if not path or not Path(path).exists():
            raise HTTPException(404, "No website audit yet: make one first.")
        return FileResponse(path, filename=Path(path).name)

    @app.get("/api/sites/{name}/ai-visibility")
    def ai_visibility(name: str) -> dict:
        from . import geo

        with _db() as conn:
            site = site_or_404(conn, name)
            return {**geo.visibility(conn, site), "suggestions": geo.suggest_prompts(conn, site["id"]),
                    "engines": list(geo.ENGINES)}

    @app.post("/api/sites/{name}/ai-visibility/prompts")
    def ai_add_prompt(name: str, body: PromptBody) -> dict:
        from . import geo

        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return {"id": geo.add_prompt(conn, site["id"], body.prompt, actor=actor)}
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.delete("/api/sites/{name}/ai-visibility/prompts/{prompt_id}")
    def ai_remove_prompt(name: str, prompt_id: int) -> dict:
        from . import geo

        with _db() as conn:
            return {"removed": geo.remove_prompt(conn, site_or_404(conn, name)["id"], prompt_id, actor=actor)}

    @app.post("/api/sites/{name}/ai-visibility/answers")
    def ai_record(name: str, body: AnswerBody) -> dict:
        from . import geo

        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return geo.record_answer(conn, site, prompt=body.prompt, engine=body.engine, answer=body.answer[:20000],
                                         sources=body.sources[:100], recorded_by=actor)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.get("/api/sites/{name}/logs")
    def bot_logs(name: str) -> dict:
        from . import logs

        with _db() as conn:
            return logs.report(conn, site_or_404(conn, name)["id"])

    @app.post("/api/sites/{name}/logs/import")
    def bot_logs_import(name: str, body: UploadBody) -> dict:
        import base64
        import binascii

        from . import logs

        if len(body.content_b64) > 70_000_000:
            raise HTTPException(413, "File too large for the app (about 50 MB). Use: seo logs import <site> <file>")
        try:
            data = base64.b64decode(body.content_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "The file could not be read") from None
        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return logs.import_log(conn, site["id"], data, name=body.filename, actor=actor)
            except (logs.LogError, OSError, EOFError) as exc:
                raise HTTPException(422, str(exc)) from None

    @app.get("/api/sites/{name}/backlinks")
    def backlinks(name: str) -> dict:
        from . import authority

        with _db() as conn:
            return authority.summary(conn, site_or_404(conn, name))

    @app.post("/api/sites/{name}/backlinks/import")
    def backlinks_import(name: str, body: UploadBody) -> dict:
        import base64
        import binascii

        from . import offpage

        if len(body.content_b64) > 28_000_000:
            raise HTTPException(413, "File too large (limit about 20 MB)")
        try:
            data = base64.b64decode(body.content_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "The file could not be read") from None
        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return offpage.import_backlinks(conn, site, body.filename[:200], data=data)
            except offpage.OffpageError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.post("/api/sites/{name}/backlinks/page-rank")
    def backlinks_page_rank(name: str) -> dict:
        from . import authority

        with _db() as conn:
            site = site_or_404(conn, name)
            domains = [d["domain"] for d in authority.referring_domains(conn, site["id"])][:1000]
            try:
                return authority.page_rank(conn, domains + [authority.domain_of(site["base_url"])])
            except (authority.AuthorityError, httpx.HTTPError) as exc:
                raise HTTPException(409, str(exc)) from None

    # ------------------------------------------------------------------ Index watch, Hack watch, local, link finder

    def _site_job(kind: str, name: str, label: str, run) -> dict:
        """A background job that opens its own connection and works on one site."""
        from . import background

        def work(progress) -> dict:
            conn = db.connect()
            try:
                return run(conn, sites.get_site(conn, name), progress)
            finally:
                conn.close()
        return job_call(background.start, kind, name, work, site=name, label=label)

    @app.get("/api/sites/{name}/watch")
    def site_watch(name: str) -> dict:
        from . import gsc, indexwatch, vault

        with _db() as conn:
            site = site_or_404(conn, name)
            idx = indexwatch.summary(conn, site)
            hacks = [{"url": r["url"], "checked_at": r["checked_at"],
                      "problems": json.loads(r["result"]).get("problems") or []}
                     for r in conn.execute("SELECT url, checked_at, result FROM hack_checks WHERE site_id = ? ORDER BY url",
                                           (site["id"],))]
            live = not launch.preview_for(site)
            return {"index": {**idx, "connected": bool(site["gsc_property"]), "signed_in": bool(vault.get(gsc.KEYRING_REF)),
                              "live": live},
                    "hack": {"checked": len(hacks), "last_check": max((h["checked_at"] for h in hacks), default=None),
                             "problems": [{"url": h["url"], **p} for h in hacks for p in h["problems"]], "live": live}}

    @app.post("/api/sites/{name}/watch/index")
    def site_watch_index(name: str) -> dict:
        from . import indexwatch
        from . import jobs as J

        with _db() as conn:
            site = site_or_404(conn, name)
            if not site["gsc_property"]:
                raise HTTPException(409, "Connect Search Console for this site first (Setup).")

        def run(conn, site, progress) -> dict:
            progress("Asking Google about each page")
            session = J._gsc_session()
            if session is None:
                raise RuntimeError("Not signed in to Search Console, or the sign-in expired: sign in again in Setup.")
            res = indexwatch.run(conn, site, session)
            if res.get("skipped"):
                raise RuntimeError(res["skipped"])
            if checks.latest_crawl(conn, site["id"]):
                checks.run_audit(conn, site["id"])
            return res
        return _site_job("index_check", name, "Google index check", run)

    @app.post("/api/sites/{name}/watch/hack")
    def site_watch_hack(name: str) -> dict:
        from . import hackwatch

        with _db() as conn:
            site_or_404(conn, name)

        def run(conn, site, progress) -> dict:
            progress("Opening the key pages as a visitor, a visitor from Google and Googlebot")
            res = hackwatch.run(conn, site)
            if res.get("skipped"):
                raise RuntimeError(res["skipped"])
            if checks.latest_crawl(conn, site["id"]):
                checks.run_audit(conn, site["id"])
            return {"checked": res["checked"], "problems": len(res["problems"])}
        return _site_job("hack_check", name, "Hack check", run)

    @app.get("/api/sites/{name}/local")
    def site_local(name: str) -> dict:
        from . import localseo

        with _db() as conn:
            site = site_or_404(conn, name)
            crawl = checks.latest_crawl(conn, site["id"])
            home = conn.execute("""SELECT s.facts FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
                                   WHERE s.crawl_id = ? AND p.url = ?""",
                                (crawl["id"], crawl["start_url"])).fetchone() if crawl else None
            facts = json.loads(home["facts"] or "{}") if home and home["facts"] else {}
            from . import places

            snap = places.latest(conn, site["id"])
            profile = {**dict(snap), "competitors": json.loads(snap["competitors"] or "[]")} if snap else None
            return {"local": localseo.is_local(site, facts), **localseo.page_ideas(conn, site),
                    "profile": profile, "places_key": bool(places.key())}

    @app.post("/api/sites/{name}/local/profile")
    def site_local_profile(name: str) -> dict:
        from . import places

        with _db() as conn:
            site_or_404(conn, name)
        if not places.key():
            raise HTTPException(409, "Add your Google Places key first (Setup > Free data keys).")

        def run(conn, site, progress) -> dict:
            progress("Asking Google Maps about your Business Profile")
            snap = places.check(conn, site)
            if checks.latest_crawl(conn, site["id"]):
                checks.run_audit(conn, site["id"])
            return {"found": bool(snap["place_id"]), "reviews": snap["reviews"], "rank": snap["rank"]}
        return _site_job("business_profile", name, "Google Business Profile", run)

    @app.post("/api/sites/{name}/backlinks/bing")
    def backlinks_bing(name: str) -> dict:
        from . import bing

        with _db() as conn:
            site_or_404(conn, name)
        if not bing.key():
            raise HTTPException(409, "Add your free Bing Webmaster key first (Setup > Free data keys).")

        def run(conn, site, progress) -> dict:
            progress("Asking Bing for your links")
            return bing.import_links(conn, site)
        return _site_job("bing", name, "Backlinks from Bing", run)

    @app.post("/api/sites/{name}/backlinks/broken")
    def backlinks_broken(name: str, body: UrlsBody) -> dict:
        from . import linkfinder

        urls = [u.strip() for u in body.urls if u.strip()][:10]
        if not urls:
            raise HTTPException(422, "Give at least one page address of another site.")
        with _db() as conn:
            site_or_404(conn, name)

        def run(conn, site, progress) -> dict:
            pages = []
            for i, u in enumerate(urls):
                progress(f"Checking the links on {u}", i, len(urls))
                try:
                    res = linkfinder.scan(conn, site, u)
                except linkfinder.LinkFinderError as exc:
                    pages.append({"page": u, "skipped": str(exc), "dead": []})
                    continue
                res["prospect"] = bool(linkfinder.add_prospects(conn, site, res))
                pages.append(res)
            return {"pages": pages}
        return _site_job("broken_links", name, "Broken-link finder", run)

    @app.get("/api/sites/{name}/backlinks/broken")
    def backlinks_broken_result(name: str) -> dict:
        from . import background

        return background.get("broken_links", name)

    @app.get("/api/sites/{name}/backlinks/spam")
    def backlinks_spam(name: str) -> dict:
        from . import authority, bing

        with _db() as conn:
            site = site_or_404(conn, name)
            return {**authority.spam_watch(conn, site), "bing_key": bool(bing.key()),
                    "bing_last": json.loads(site["config"] or "{}").get("bing_backlinks_at")}

    @app.get("/api/sites/{name}/backlinks/disavow")
    def backlinks_disavow(name: str):
        from fastapi.responses import PlainTextResponse

        from . import authority

        with _db() as conn:
            site = site_or_404(conn, name)
            text = authority.disavow_file(authority.spam_watch(conn, site))
        return PlainTextResponse(text, headers={"Content-Disposition": f'attachment; filename="{name}-disavow.txt"'})

    @app.get("/api/sites/{name}/ideas")
    def keyword_ideas(name: str, seed: str, lang: str = "en", country: str = "us", deep: bool = False) -> dict:
        from . import ideas

        if not (re.fullmatch(r"[a-z]{2,3}", lang) and re.fullmatch(r"[a-z]{2}", country)):
            raise HTTPException(422, "lang must be a language code (en) and country a 2-letter code (us)")
        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                return ideas.ideas(conn, site["id"], seed, lang=lang, country=country, deep=deep)
            except ideas.IdeasError as exc:
                raise HTTPException(409, str(exc)) from None

    @app.get("/api/sites/{name}/keyword-groups")
    def keyword_groups(name: str, days: int = 28) -> dict:
        from . import keywords as K

        with _db() as conn:
            site = site_or_404(conn, name)
            return {"groups": K.groups(conn, site["id"], max(7, min(days, 180)))}

    @app.get("/api/sites/{name}/cannibalization")
    def cannibalization(name: str, days: int = 28) -> dict:
        from . import keywords as K

        with _db() as conn:
            site = site_or_404(conn, name)
            return {"searches": K.cannibalization(conn, site["id"], max(7, min(days, 180)))}

    @app.get("/api/sites/{name}/opportunities")
    def opportunities(name: str, days: int = 28, target: int = 3) -> dict:
        from . import keywords as K

        with _db() as conn:
            site = site_or_404(conn, name)
            value = json.loads(site["config"] or "{}").get("value") or {}
            return K.opportunities(conn, site["id"], max(7, min(days, 180)), target=max(1, min(target, 10)),
                                   conversion_rate=value.get("conversion_rate"), customer_value=value.get("customer_value"))

    @app.post("/api/sites/{name}/value")
    def set_value(name: str, body: ValueBody) -> dict:
        if not (0 < body.conversion_rate <= 1) or not (0 < body.customer_value <= 10_000_000):
            raise HTTPException(422, "conversion rate must be between 0 and 100% and the customer value positive")
        with _db() as conn:
            site_or_404(conn, name)
            sites.update_config(conn, name, value={"conversion_rate": body.conversion_rate,
                                                   "customer_value": body.customer_value, "currency": body.currency[:8]})
        return {"saved": True}

    @app.get("/api/sites/{name}/speed")
    def site_speed(name: str, device: str = "mobile") -> dict:
        from . import speed

        with _db() as conn:
            site = site_or_404(conn, name)
            return {"tests": speed.latest(conn, site["id"], "desktop" if device == "desktop" else "mobile"),
                    "available": speed.available(), "job": speed.job(name)}

    @app.post("/api/sites/{name}/speed")
    def run_speed(name: str, body: SpeedBody) -> dict:
        from . import speed

        with _db() as conn:
            site = site_or_404(conn, name)
            device = "desktop" if body.device == "desktop" else "mobile"
            if body.background:
                device = body.device if body.device in ("mobile", "desktop", "both") else "both"
                if not speed.available().get("lighthouse") and not speed.available().get("psi_key"):
                    raise HTTPException(409, "Speed tests need Lighthouse on this PC or a PageSpeed key (Setup).")
                return {"started": True, "job": job_call(speed.start_in_background, name, urls=body.urls,
                                                         limit=max(1, min(body.limit, 25)), device=device)}
            try:
                results = speed.test_site(conn, site, urls=body.urls, limit=max(1, min(body.limit, 25)),
                                          device=device)
            except speed.SpeedError as exc:
                raise HTTPException(409, str(exc)) from None
            checks_summary = None
            if checks.latest_crawl(conn, site["id"]):
                checks_summary = checks.run_audit(conn, site["id"])
        return {"tested": len(results), "errors": [r.error for r in results if r.error], "audit": checks_summary}

    @app.get("/api/sites/{name}/inspect")
    def inspect_page(name: str, url: str, render: bool = False) -> dict:
        """Live inspection of one URL. Pages of this site also get Search Console, links-in and speed data."""
        from . import inspector
        from .crawler import site_key

        if not url.lower().startswith(("http://", "https://")):
            raise HTTPException(422, "Give a full address starting with http:// or https://")
        with _db() as conn:
            site = site_or_404(conn, name)
        try:
            rep = inspector.inspect(url, do_render=render)
        except inspector.InspectError as exc:
            raise HTTPException(409, str(exc)) from None
        if site_key(rep["http"].get("final_url") or rep["url"]) == site_key(site["base_url"]) and "summary" in rep:
            with _db() as conn:
                rep = inspector.with_site_data(conn, site, rep)
        return rep

    @app.get("/api/sites/{name}/pages")
    def list_pages(name: str) -> dict:
        """URLs from the latest crawl (for the inspector's picker)."""
        with _db() as conn:
            site = site_or_404(conn, name)
            crawl = checks.latest_crawl(conn, site["id"])
            if not crawl:
                return {"pages": []}
            rows = conn.execute(
                """SELECT p.url, s.status_code, s.title FROM crawl_snapshots s JOIN pages p ON p.id = s.page_id
                   WHERE s.crawl_id = ? ORDER BY COALESCE(s.depth, 99), p.url LIMIT 2000""", (crawl["id"],)).fetchall()
            return {"pages": [dict(r) for r in rows]}

    @app.get("/api/proposals")
    def list_proposals(status: str = "pending", site: str | None = None) -> dict:
        with _db() as conn:
            site_id = site_or_404(conn, site)["id"] if site else None
            rows = P.list_(conn, site_id, None if status == "all" else status)
            return {"proposals": [proposal_view(conn, r) for r in rows]}

    @app.get("/api/proposals/{pid}")
    def get_proposal(pid: int) -> dict:
        with _db() as conn:
            return proposal_view(conn, proposal_or_404(conn, pid))

    @app.get("/api/proposals/{pid}/diff")
    def proposal_diff(pid: int) -> dict:
        """The full code diff of a 'Code fixes' proposal, for review before approving."""
        from . import fixer

        with _db() as conn:
            proposal_or_404(conn, pid)
            try:
                return fixer.diff(conn, pid)
            except fixer.FixError as exc:
                raise HTTPException(409, str(exc)) from None

    # ------------------------------------------------------------------ fix it (Claude Code makes the changes)

    # ------------------------------------------------------------------ business profile (what the site sells, to whom)

    @app.get("/api/sites/{name}/business")
    def business_get(name: str) -> dict:
        from . import business

        with _db() as conn:
            site_or_404(conn, name)
            return business.get(conn, name)

    @app.put("/api/sites/{name}/business")
    def business_put(name: str, body: BusinessBody) -> dict:
        from . import business

        with _db() as conn:
            site_or_404(conn, name)
            try:
                return business.save(conn, name, fields=body.fields, document=body.document, actor=actor)
            except business.BusinessError as exc:
                raise HTTPException(422, str(exc)) from None

    @app.post("/api/sites/{name}/business/draft")
    def business_draft(name: str) -> dict:
        """A first document from what the website says; not saved until the owner saves it."""
        from . import business

        with _db() as conn:
            site_or_404(conn, name)
            return {"document": business.draft(conn, name)}

    # ------------------------------------------------------------------ marketing skills (Marketing screen)

    @app.get("/api/marketing/skills")
    def marketing_skills() -> dict:
        """The tool's marketing skills, grouped; the local model (default, free) and the optional Claude."""
        from . import fixer, local_ai, marketing

        return {"skills": marketing.skills(), "local": local_ai.status(),
                "claude": {"installed": bool(fixer.claude_path()), "account": claude_account()}}

    @app.get("/api/sites/{name}/marketing")
    def marketing_results(name: str) -> dict:
        from . import marketing

        with _db() as conn:
            site_or_404(conn, name)
        return {"results": marketing.results(name)}

    @app.get("/api/sites/{name}/marketing/{file}")
    def marketing_result(name: str, file: str) -> dict:
        from . import marketing

        with _db() as conn:
            site_or_404(conn, name)
        try:
            return {"file": file, "text": marketing.read_result(name, file)}
        except marketing.MarketingError as exc:
            raise HTTPException(404, str(exc)) from None

    @app.post("/api/sites/{name}/marketing")
    def marketing_run(name: str, body: MarketingBody) -> dict:
        """Run one skill for this site in the background: on the local model (default, free) or, if chosen, Claude."""
        from . import fixer, marketing

        with _db() as conn:
            site_or_404(conn, name)
        if body.skill not in {s["id"] for s in marketing.skills()}:
            raise HTTPException(422, f"No skill called {body.skill!r}.")
        if not body.request.strip():
            raise HTTPException(422, "Say what you want it to do.")
        if body.engine == "claude" and not fixer.claude_path():
            raise HTTPException(409, "Claude Code is not installed on this PC. Run it on the local model instead.")
        return {"started": True, "job": job_call(marketing.start_in_background, name, body.skill, body.request,
                                                 body.engine)}

    # ------------------------------------------------------------------ background jobs (the Activity panel)

    @app.get("/api/jobs")
    def jobs_list() -> dict:
        """Everything running in the background (and what finished in the last minutes), for every screen."""
        from . import background

        return {"jobs": background.all_jobs()}

    @app.get("/api/jobs/{kind}/{key}")
    def job_one(kind: str, key: str) -> dict:
        """One job with its full result (a report's HTML for the preview), fetched once when it finishes."""
        from . import background

        return background.get(kind, key)

    # ------------------------------------------------------------------ client audits (not the owner's own sites)

    def client_call(fn, *args, **kw):
        from . import clientaudit

        try:
            return fn(*args, **kw)
        except clientaudit.ClientAuditError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.get("/api/client-audits")
    def client_audits() -> dict:
        """Past and running client audits, newest first."""
        from . import clientaudit

        with _db() as conn:
            return {"audits": clientaudit.list_(conn)}

    @app.post("/api/client-audits")
    def client_audit_new(body: ClientAuditBody) -> dict:
        """Audit any address: kept apart from the owner's websites. Starts in the background."""
        from . import clientaudit

        with _db() as conn:
            found = client_call(clientaudit.add, conn, body.address)
        started = clientaudit.start(found["name"], pages=body.pages, review=body.reviewer(), pdf=body.pdf,
                                    speed=max(0, min(body.speed, 10)))
        return {**found, "started": started}

    @app.post("/api/client-audits/{name}/run")
    def client_audit_run(name: str, body: ClientAuditBody) -> dict:
        from . import clientaudit

        with _db() as conn:
            client_call(clientaudit._client, conn, name)
        if not clientaudit.start(name, pages=body.pages, review=body.reviewer(), pdf=body.pdf,
                                 review_only=body.review_only, speed=max(0, min(body.speed, 10))):
            raise HTTPException(409, "This client audit is already running.")
        return {"started": True}

    @app.get("/api/local-ai")
    def local_ai_info() -> dict:
        """Whether Ollama is on this PC, running, and which model would review screenshots (free, local)."""
        from . import local_ai

        return local_ai.status()

    @app.delete("/api/client-audits/{name}")
    def client_audit_delete(name: str) -> dict:
        from . import clientaudit

        with _db() as conn:
            return client_call(clientaudit.delete, conn, name)

    @app.get("/api/claude")
    def claude_info() -> dict:
        """Whether Claude Code is on this PC and which account it would use, so every button that starts it can
        say so before it runs."""
        from . import fixer

        return {"installed": bool(fixer.claude_path()), "account": claude_account()}

    @app.get("/api/sites/{name}/fixes")
    def fixes_view(name: str) -> dict:
        """How fixes are made for this site (code branch or page proposals), whether Claude Code is installed,
        and the running/last fix job."""
        from . import fixer

        with _db() as conn:
            site = site_or_404(conn, name)
            route = fixer.route(site)
            adapter = _publish_adapter(site)
            from . import audit_report

            platform = audit_report.detect_platform(conn, site, checks.latest_crawl(conn, site["id"]))
        from . import rulefix

        return {"route": route, "claude": bool(fixer.claude_path()), "status": fixer.status(name),
                "kind": site["kind"], "platform": platform, "connected": bool(adapter), "adapter": adapter,
                "claude_account": claude_account(), "rule_codes": rulefix.fixable_codes()}

    @app.post("/api/sites/{name}/fixes")
    def fixes_start(name: str, body: FixBody) -> dict:
        """Fix the chosen findings (refs like SEO-01; empty = all main findings): rules first (no AI), then Claude
        Code for the rest when use_claude. Nothing is published: code changes wait as one 'Code fixes' proposal,
        page changes as proposals."""
        from . import fixer

        with _db() as conn:
            site = site_or_404(conn, name)
        if not _publish_adapter(site) and not body.drafts_ok:
            raise HTTPException(409, "This website is not connected, so nothing on it can change: fixes would only be "
                                     "drafts in Approvals. Connect the site in Setup, or confirm that drafts are fine.")
        # Rules (no AI) always run first; Claude Code only gets what they could not fix, when allowed and installed.
        use_claude = body.use_claude and bool(fixer.claude_path())
        if not fixer.start_in_background(name, [r for r in body.refs if r][:fixer.MAX_TASKS], use_claude):
            raise HTTPException(409, "Fixes are already being made for this site; wait for them to finish.")
        return {"started": True}

    # ------------------------------------------------------------------ decide (human only)

    def _publish(conn, pid: int) -> None:
        try:
            P.publish(conn, pid, actor=actor)
        except (P.ProposalError, AdapterError) as exc:
            raise HTTPException(409, f"approved, but publishing failed: {exc}") from None
        except Exception as exc:  # never a bare "Internal Server Error": say what went wrong
            raise HTTPException(409, f"approved, but publishing failed ({type(exc).__name__}): {exc}") from None

    @app.post("/api/proposals/{pid}/approve")
    def approve(pid: int, body: ApproveBody) -> dict:
        with _db() as conn:
            proposal_or_404(conn, pid)
            try:
                P.approve(conn, pid, decided_by=actor, edited_value=body.edited_value,
                          typed_confirmation=body.typed_confirmation)
            except P.ProposalError as exc:
                raise HTTPException(409, str(exc)) from None
            if body.publish:
                _publish(conn, pid)
            return proposal_view(conn, P._get(conn, pid))

    @app.post("/api/sites/{name}/approve-low-risk")
    def approve_low(name: str, body: BatchBody | None = None) -> dict:
        with _db() as conn:
            site = site_or_404(conn, name)
            only = body.ids if body is not None else None
            if only is not None and not only:
                return {"approved": []}
            return {"approved": P.approve_low_risk(conn, site["id"], decided_by=actor, only=only)}

    @app.post("/api/proposals/{pid}/reject")
    def reject(pid: int, body: RejectBody) -> dict:
        if not body.reason.strip():
            raise HTTPException(422, "a reason is required; it teaches future proposals")
        with _db() as conn:
            proposal_or_404(conn, pid)
            try:
                P.reject(conn, pid, decided_by=actor, reason=body.reason.strip())
            except P.ProposalError as exc:
                raise HTTPException(409, str(exc)) from None
            return proposal_view(conn, P._get(conn, pid))

    @app.post("/api/proposals/{pid}/publish")
    def publish(pid: int) -> dict:
        with _db() as conn:
            proposal_or_404(conn, pid)
            _publish(conn, pid)
            return proposal_view(conn, P._get(conn, pid))

    @app.post("/api/proposals/{pid}/rollback")
    def rollback(pid: int) -> dict:
        with _db() as conn:
            proposal_or_404(conn, pid)
            try:
                P.rollback(conn, pid, actor=actor)
            except (P.ProposalError, AdapterError) as exc:
                raise HTTPException(409, str(exc)) from None
            except Exception as exc:
                raise HTTPException(409, f"rollback failed ({type(exc).__name__}): {exc}") from None
            return proposal_view(conn, P._get(conn, pid))

    @app.post("/api/proposals/{pid}/verify")
    def verify_proposal(pid: int) -> dict:
        from . import gsc, vault, verify

        with _db() as conn:
            row = proposal_or_404(conn, pid)
            if row["status"] not in ("published", "measured"):
                raise HTTPException(409, "only published changes can be checked")
            session = None
            if vault.get(gsc.KEYRING_REF):
                try:
                    session = gsc.authorized_session()
                except Exception:
                    session = None
            verify.run(conn, proposal_id=pid, session=session)
            return proposal_view(conn, P._get(conn, pid))

    def _start_crawl_job(name: str, body: CrawlBody) -> dict:
        import asyncio

        from . import background

        limit = max(1, min(body.max_pages, 2000))

        def work(progress) -> dict:
            with _db() as c:
                site = sites.get_site(c, name)
            progress("Reading pages", 0, None)
            started = utcnow()
            crawler = launch.make_crawler(
                site, max_pages=limit,
                on_page=lambda done, queued: progress(f"Read {done} of {queued} pages found", done, queued))
            result = asyncio.run(crawler.run())
            progress("Checking every page", len(result.pages), len(result.pages))
            with _db() as c:
                if not sites.exists(c, site["id"]):
                    raise RuntimeError("This site was removed while it was being crawled; nothing was saved.")
                crawl_id = save_crawl(c, site["id"], result, started_at=started, max_pages=limit)
                summary = checks.run_audit(c, site["id"], crawl_id)
            visual_started = False
            if body.visual and not os.environ.get("SCC_NO_VISUAL"):
                try:
                    from . import visual

                    visual_started = visual.capture_in_background(name, review=body.design_review)
                except Exception:  # noqa: BLE001  (screenshots are optional)
                    visual_started = False
            return {"crawl_id": crawl_id, "urls": len(result.pages), "audit": summary,
                    "visual_started": visual_started}

        return background.start("crawl", name, work, site=name)

    @app.post("/api/sites/{name}/crawl")
    async def crawl(name: str, body: CrawlBody) -> dict:
        with _db() as conn:
            site = site_or_404(conn, name)
            try:
                launch.ensure_preview_running(site, conn)
            except launch.LaunchError as exc:
                raise HTTPException(409, str(exc)) from None
        if body.background:
            return {"started": True, "job": job_call(_start_crawl_job, name, body)}
        started = utcnow()
        result = await launch.make_crawler(site, max_pages=max(1, min(body.max_pages, 2000))).run()
        with _db() as conn:
            if not sites.exists(conn, site["id"]):
                raise HTTPException(409, "This site was removed while it was being crawled; nothing was saved.")
            crawl_id = save_crawl(conn, site["id"], result, started_at=started, max_pages=body.max_pages)
            summary = checks.run_audit(conn, site["id"], crawl_id)
        visual_started = False
        if body.visual and not os.environ.get("SCC_NO_VISUAL"):
            try:  # the UI/UX review: phone + desktop screenshots of the key pages, in the background
                from . import visual

                visual_started = visual.capture_in_background(name, review=body.design_review)
            except Exception:  # noqa: BLE001  (screenshots are optional; the crawl result stands)
                visual_started = False
        return {"crawl_id": crawl_id, "urls": len(result.pages), "audit": summary, "visual_started": visual_started}

    # ------------------------------------------------------------------ rendered pages (screenshots, design review)

    @app.post("/api/sites/{name}/visual/capture")
    def visual_capture(name: str, body: VisualBody) -> dict:
        """Start a phone + desktop capture of the key pages in the background (poll GET .../visual for status)."""
        from . import visual

        with _db() as conn:
            site_or_404(conn, name)
        urls = [u for u in (body.urls or []) if u.strip()][:20] or None
        if not visual.capture_in_background(name, urls=urls, max_pages=max(1, min(body.max_pages, 20)),
                                            review=body.design_review and not os.environ.get("SCC_NO_VISUAL"),
                                            reviewer=body.reviewer):
            raise HTTPException(409, "A capture of this site is already running.")
        return {"started": True}

    @app.get("/api/sites/{name}/visual")
    def visual_view(name: str) -> dict:
        from . import visual

        with _db() as conn:
            site = site_or_404(conn, name)
            auto = visual.findings(conn, site)
        summ = visual.summary(name)
        base = f"/api/sites/{name}/visual/files/"
        for p in summ["pages"]:
            p["screenshot_urls"] = {vp: {k: base + f for k, f in (shots or {}).items()}
                                    for vp, shots in p.pop("screenshots").items()}
        expert = visual.expert_findings(name)
        for f in auto + expert:
            f["screenshot_url"] = base + Path(f["screenshot"]).name if f.get("screenshot") else None
            f.pop("screenshot", None)
        return {"status": visual.status(name), **summ, "findings": auto, "expert": expert}

    @app.get("/api/sites/{name}/visual/files/{filename}")
    def visual_file(name: str, filename: str):
        """A screenshot, only from this site's own visual folder (file names are checked; no paths)."""
        from . import visual

        with _db() as conn:
            site_or_404(conn, name)
        path = visual.file_path(name, filename)
        if path is None:
            raise HTTPException(404, "no such screenshot")
        return FileResponse(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg",
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/sites/{name}/area-score")
    def area_score_set(name: str, body: AreaScoreBody) -> dict:
        """The auditor's own score for one area of the report (final, labelled in the PDF, kept across runs)."""
        from . import clientaudit

        with _db() as conn:
            site = site_or_404(conn, name)
            if body.score is not None and not 0 <= body.score <= 100:
                raise HTTPException(422, "A score is 0 to 100.")
            own = dict(json.loads(site["config"] or "{}").get("auditor_scores") or {})
            if body.score is None:
                own.pop(body.area, None)
            else:
                own[body.area] = {"score": body.score, "note": body.note.strip()[:300]}
            sites.update_config(conn, name, auditor_scores=own)
            site = sites.get_site(conn, name)
        rewriting = False
        if body.rewrite and sites.is_client_audit(site) and json.loads(site["config"] or "{}").get("client_last"):
            rewriting = clientaudit.start(name, review="none", review_only=True, speed=0)
        return {"auditor_scores": own, "rewriting": rewriting}

    @app.post("/api/sites/{name}/design-score")
    def design_score(name: str, body: DesignScoreBody) -> dict:
        """The auditor's own UI/UX design score: it replaces the AI score sheet in the report and stays until cleared.
        For a client audit the PDF is written again with it, in the background."""
        from . import clientaudit, visual

        with _db() as conn:
            site = site_or_404(conn, name)
        if body.score is not None and not 0 <= body.score <= 100:
            raise HTTPException(422, "The design score is 0 to 100.")
        sheet = visual.set_owner_design_score(name, body.score, body.note)
        rewriting = False
        if body.rewrite and sites.is_client_audit(site):
            last = json.loads(site["config"] or "{}").get("client_last")
            if last:
                rewriting = clientaudit.start(name, review="none", review_only=True, speed=0)
        return {"score": body.score, "sheet": sheet, "rewriting": rewriting}

    @app.post("/api/sites/{name}/visual/review")
    def visual_review(name: str) -> dict:
        """Paid design review by Claude (only when the Claude add-on is connected and its cap is above $0)."""
        from . import ai

        with _db() as conn:
            return addon_call(ai.design_review, conn, site_or_404(conn, name), actor=actor)

    # ------------------------------------------------------------------ dashboard files

    @app.get("/{path:path}", include_in_schema=False)
    def ui(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        target = (ui_dir / path).resolve()
        if path and target.is_file() and ui_dir.resolve() in target.parents:
            return FileResponse(target)
        index = ui_dir / "index.html"
        if not index.is_file():
            return JSONResponse({"detail": "dashboard not built: cd desktop && npm install && npm run build"},
                                status_code=503)
        return FileResponse(index, headers={"Cache-Control": "no-store"})

    return app
