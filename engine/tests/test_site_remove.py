"""Removing a site deletes its stored data but keeps the audit log, and leaves other sites alone."""

from scc import geo, sites


def test_remove_site_keeps_other_sites(conn):
    a = sites.add_site(conn, "a", "https://a.example/", "custom")
    b = sites.add_site(conn, "b", "https://b.example/", "custom")
    geo.add_prompt(conn, a, "best a", actor="t")
    geo.add_prompt(conn, b, "best b", actor="t")
    out = sites.remove_site(conn, "a")
    assert out["removed"] == "a" and out["rows"] >= 1
    assert [s["name"] for s in sites.list_sites(conn)] == ["b"]
    assert conn.execute("SELECT COUNT(*) FROM ai_prompts WHERE site_id = ?", (b,)).fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'site.remove'").fetchone()[0] == 1
    sites.add_site(conn, "a", "https://a.example/", "custom")  # the name can be used again
