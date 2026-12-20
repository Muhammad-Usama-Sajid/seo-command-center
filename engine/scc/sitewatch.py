"""Site watch: the things that take a site offline overnight. Certificate expiry, domain expiry, a
nameserver change, and the homepage not answering (or redirecting somewhere it shouldn't).

Free: a TLS handshake, RDAP (the registries' public lookup that replaced WHOIS) and one HTTP request
per site per night. The tool never renews or changes anything; it warns, with the date, early enough
to act. Rules adapted from the public ai-employees web-platform-guard routine.
"""

from __future__ import annotations

import json
import socket
import ssl
import sqlite3
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from . import sites
from .config import USER_AGENT, http_problem, utcnow

CERT_WARN_DAYS = 14
DOMAIN_WARN_DAYS = 30
RESERVED_TLDS = {"test", "example", "invalid", "localhost", "local", "internal"}  # can never be real sites
DOWN_AFTER = 2  # consecutive failed checks before "site down" (one blip is not an outage)
# Second-level public suffixes common for small businesses (a full public-suffix list is not needed here).
TWO_LEVEL = {"co.uk", "org.uk", "me.uk", "ltd.uk", "plc.uk", "com.au", "net.au", "org.au", "co.nz", "org.nz",
             "com.pk", "org.pk", "net.pk", "co.za", "com.br", "com.mx", "co.in", "com.sg", "com.my", "co.jp",
             "com.tr", "com.ng", "co.ke", "com.eg", "com.sa", "com.ar", "co.id", "com.ph"}


def registrable(host: str) -> str:
    labels = host.lower().strip(".").removeprefix("www.").split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in TWO_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def cert_expiry(host: str, port: int = 443, timeout: float = 10) -> dict:
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock, ctx.wrap_socket(sock, server_hostname=host) as tls:
            cert = tls.getpeercert()
    except ssl.SSLCertVerificationError as exc:
        return {"ok": False, "error": f"the certificate is not valid ({exc.verify_message})"}
    except (OSError, ssl.SSLError) as exc:
        return {"ok": False, "error": http_problem(exc)}
    expires = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    issuer = dict(x[0] for x in cert.get("issuer", ())).get("organizationName")
    return {"ok": True, "expires": expires.date().isoformat(), "days_left": (expires - datetime.now(timezone.utc)).days,
            "issuer": issuer}


def domain_info(domain: str, *, transport=None) -> dict:
    """Expiry date and nameservers from RDAP (rdap.org forwards to the right registry)."""
    try:
        with httpx.Client(timeout=20, follow_redirects=True, transport=transport,
                          headers={"User-Agent": USER_AGENT, "Accept": "application/rdap+json"}) as c:
            r = c.get(f"https://rdap.org/domain/{domain}")
    except httpx.HTTPError as exc:
        return {"ok": False, "error": http_problem(exc)}
    if r.status_code != 200:
        return {"ok": False, "error": f"the registry has no public record for {domain} (HTTP {r.status_code})"}
    data = r.json()
    expires = next((e.get("eventDate") for e in data.get("events", []) if e.get("eventAction") == "expiration"), None)
    ns = sorted({(n.get("ldhName") or "").lower().rstrip(".") for n in data.get("nameservers", []) if n.get("ldhName")})
    out = {"ok": True, "nameservers": ns, "expires": None, "days_left": None}
    if expires:
        d = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        out.update(expires=d.date().isoformat(), days_left=(d - datetime.now(timezone.utc)).days)
    return out


def homepage(url: str, *, transport=None) -> dict:
    import time

    host = urlsplit(url).hostname or ""
    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=20, follow_redirects=True, transport=transport, headers={"User-Agent": USER_AGENT}) as c:
            r = c.get(url)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": http_problem(exc)}
    final = urlsplit(str(r.url)).hostname or ""
    allowed = {host, host.removeprefix("www."), "www." + host.removeprefix("www.")}
    if final not in allowed:
        return {"ok": False, "status": r.status_code, "error": f"the homepage now redirects to another site ({final})"}
    if r.status_code >= 400:
        return {"ok": False, "status": r.status_code, "error": f"the homepage answers with error {r.status_code}"}
    return {"ok": True, "status": r.status_code, "ms": int((time.perf_counter() - t0) * 1000)}


def check_site(conn: sqlite3.Connection, site: sqlite3.Row, *, transport=None, rdap_transport=None,
               cert=cert_expiry) -> dict:
    """One night's check; keeps state (nameservers, failure streak) in the site config. Returns alerts."""
    cfg = json.loads(site["config"] or "{}")
    prev = cfg.get("watch") or {}
    url = site["base_url"]
    host = urlsplit(url).hostname or ""
    alerts: list[dict] = []
    res: dict = {"checked_at": utcnow()}

    home = homepage(url, transport=transport)
    res["homepage"] = home
    streak = 0 if home["ok"] else prev.get("failures", 0) + 1
    res["failures"] = streak
    if not home["ok"] and streak >= DOWN_AFTER:
        alerts.append({"kind": "down", "severity": "high",
                       "message": f"{host} is not working: {home['error']} (failed {streak} checks in a row)."})
    if url.startswith("https://"):
        c = cert(host)
        res["certificate"] = c
        if not c["ok"]:
            alerts.append({"kind": "certificate", "severity": "high", "message": f"{host}: {c['error']}."})
        elif c["days_left"] <= CERT_WARN_DAYS:
            alerts.append({"kind": "certificate", "severity": "high" if c["days_left"] <= 7 else "medium",
                           "message": f"The security certificate of {host} expires on {c['expires']}. Most hosts renew "
                                      "it automatically; if it is still not renewed a few days before, ask the host."})
    dom = registrable(host)
    d = domain_info(dom, transport=rdap_transport)
    res["domain"] = {"name": dom, **d}
    if d["ok"]:
        if d.get("days_left") is not None and d["days_left"] <= DOMAIN_WARN_DAYS:
            alerts.append({"kind": "domain", "severity": "high" if d["days_left"] <= 7 else "medium",
                           "message": f"The domain {dom} expires on {d['expires']}. Check that auto-renew is on and "
                                      "the card on file is valid at your registrar."})
        before = prev.get("nameservers")
        if before and d["nameservers"] and before != d["nameservers"]:
            alerts.append({"kind": "nameservers", "severity": "high",
                           "message": f"The nameservers of {dom} changed from {', '.join(before)} to "
                                      f"{', '.join(d['nameservers'])}. If nobody planned this, someone may have taken "
                                      "control of the domain: check your registrar account now."})
        res["nameservers"] = d["nameservers"] or before
    else:
        res["nameservers"] = prev.get("nameservers")  # a failed lookup must not reset what we know
    res["alerts"] = alerts
    sites.update_config(conn, site["name"], watch={k: v for k, v in res.items() if k != "alerts"} | {
        "nameservers": res.get("nameservers"), "failures": streak})
    return res


def run(conn: sqlite3.Connection, **kw) -> dict:
    """Every live site (sites still in Launch Mode have no domain to watch)."""
    from . import launch

    out = {}
    for site in sites.list_sites(conn):
        host = urlsplit(site["base_url"]).hostname or ""
        if (launch.preview_for(site) or host in ("localhost",) or host.replace(".", "").isdigit()
                or host.rsplit(".", 1)[-1] in RESERVED_TLDS):
            continue
        try:
            out[site["name"]] = check_site(conn, site, **kw)
        except Exception as exc:  # one site must not stop the others
            out[site["name"]] = {"error": f"{type(exc).__name__}: {exc}", "alerts": []}
    return out


def status(conn: sqlite3.Connection) -> list[dict]:
    rows = []
    for site in sites.list_sites(conn):
        w = json.loads(site["config"] or "{}").get("watch")
        if w:
            rows.append({"site": site["name"], **w})
    return rows
