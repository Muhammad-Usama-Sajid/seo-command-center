"""Site watch: certificate, domain expiry, nameserver changes, homepage down or hijacked."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from scc import sites, sitewatch


def rdap(days_left: int, ns: list[str]):
    exp = (datetime.now(timezone.utc) + timedelta(days=days_left, hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return httpx.MockTransport(lambda r: httpx.Response(200, json={
        "events": [{"eventAction": "expiration", "eventDate": exp}],
        "nameservers": [{"ldhName": n} for n in ns]}))


def home(status=200, to=None):
    def h(req):
        if to and req.url.path == "/" and req.url.host == "rosies.example":
            return httpx.Response(301, headers={"location": to})
        return httpx.Response(status, text="<html>ok</html>")
    return httpx.MockTransport(h)


def cert(days):
    return lambda host: {"ok": True, "expires": "2026-12-01", "days_left": days, "issuer": "Test CA"}


def test_quiet_when_healthy(conn):
    sites.add_site(conn, "rosie", "https://www.rosies.co.uk/", "custom")
    res = sitewatch.check_site(conn, sites.get_site(conn, "rosie"), transport=home(), rdap_transport=rdap(200, ["a.ns.net"]),
                               cert=cert(60))
    assert res["alerts"] == [] and res["domain"]["name"] == "rosies.co.uk"
    w = json.loads(sites.get_site(conn, "rosie")["config"])["watch"]
    assert w["nameservers"] == ["a.ns.net"] and w["failures"] == 0


def test_expiry_and_nameserver_change(conn):
    sites.add_site(conn, "rosie", "https://rosies.example/", "custom")
    site = lambda: sites.get_site(conn, "rosie")  # noqa: E731
    sitewatch.check_site(conn, site(), transport=home(), rdap_transport=rdap(200, ["a.ns.net"]), cert=cert(60))
    res = sitewatch.check_site(conn, site(), transport=home(), rdap_transport=rdap(5, ["evil.ns.net"]), cert=cert(3))
    kinds = {a["kind"]: a for a in res["alerts"]}
    assert set(kinds) == {"certificate", "domain", "nameservers"}
    assert all(a["severity"] == "high" for a in res["alerts"])
    assert "evil.ns.net" in kinds["nameservers"]["message"] and "a.ns.net" in kinds["nameservers"]["message"]
    assert "202" in kinds["domain"]["message"]  # the date itself, not "in 5 days"


def test_down_needs_two_failures_and_hijack_redirect(conn):
    sites.add_site(conn, "rosie", "https://rosies.example/", "custom")
    site = lambda: sites.get_site(conn, "rosie")  # noqa: E731
    kw = {"rdap_transport": rdap(200, ["a.ns.net"]), "cert": cert(60)}
    assert sitewatch.check_site(conn, site(), transport=home(503), **kw)["alerts"] == []  # one blip
    res = sitewatch.check_site(conn, site(), transport=home(503), **kw)
    assert res["alerts"][0]["kind"] == "down" and "503" in res["alerts"][0]["message"]
    sitewatch.check_site(conn, site(), transport=home(), **kw)  # recovered: streak resets
    assert json.loads(site()["config"])["watch"]["failures"] == 0
    res = sitewatch.check_site(conn, site(), transport=home(to="https://casino.example/"), **kw)
    res = sitewatch.check_site(conn, site(), transport=home(to="https://casino.example/"), **kw)
    assert "redirects to another site (casino.example)" in res["alerts"][0]["message"]


def test_failed_lookup_keeps_known_nameservers(conn):
    sites.add_site(conn, "rosie", "https://rosies.example/", "custom")
    site = lambda: sites.get_site(conn, "rosie")  # noqa: E731
    sitewatch.check_site(conn, site(), transport=home(), rdap_transport=rdap(200, ["a.ns.net"]), cert=cert(60))
    down = httpx.MockTransport(lambda r: httpx.Response(503))
    sitewatch.check_site(conn, site(), transport=home(), rdap_transport=down, cert=cert(60))
    res = sitewatch.check_site(conn, site(), transport=home(), rdap_transport=rdap(200, ["a.ns.net"]), cert=cert(60))
    assert res["alerts"] == []  # no false "nameservers changed" after a failed lookup


def test_run_skips_local_and_prelaunch(conn):
    sites.add_site(conn, "local", "http://127.0.0.1:4400/", "custom")
    assert sitewatch.run(conn) == {}
