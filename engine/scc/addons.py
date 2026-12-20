"""Paid add-ons: one place that lists each optional paid service, whether it is connected, its monthly cap and spend,
what it adds, and what keeps working free without it. Nothing is spent until the owner connects a key AND sets a cap
above $0. Keys live in Windows Credential Manager (vault); caps and spend in the budgets table.
"""

from __future__ import annotations

import sqlite3

from . import ai, audit, paid, vault

ADDONS = [
    {
        "id": "dataforseo", "name": "DataForSEO", "category": "Search data", "key_ref": paid.AUTH_REF,
        "key_label": "Login and API password (login:password)", "signup": "https://app.dataforseo.com/register",
        "billing": "Prepaid, pay per use. Minimum top-up $50; the balance never expires.", "suggested_cap": 10,
        "adds": [
            "Weekly Google rank tracking (top 10, desktop + mobile) for your tracked keywords and top searches (~$0.52 per site a month)",
            "Whether Google shows an AI Overview for each tracked search, and whether it cites you (monthly)",
            "Search volume and difficulty for keyword ideas (~$0.13 per 1,000 keywords)",
            "Maps rank grid (5x5) for local clients (~$1.60 per client a month, weekly)",
            "Competitors' referring domains (cents per check)",
            "ChatGPT and Google AI Overview answers that mention your site, monthly (~$0.15)",
        ],
        "free_without": [
            "Positions and clicks from Search Console (only where you already appear)",
            "Keyword ideas from Google's search box (no volumes)",
            "Backlinks from your own exports (Search Console, Ahrefs Webmaster Tools, Bing)",
        ],
    },
    {
        "id": "anthropic", "name": "Claude API (Anthropic)", "category": "AI", "key_ref": ai.ANTHROPIC_KEY,
        "key_label": "Anthropic API key (sk-ant-...)", "signup": "https://platform.claude.com/settings/keys",
        "billing": "Pay per use; set a spend limit in the Anthropic Console as well.", "suggested_cap": 5,
        "adds": [
            "Automatic AI-visibility checks: Claude answers your tracked questions with web search, weekly",
            "Nightly drafts of titles and descriptions for pages with those issues, into Approvals (batch, half price)",
        ],
        "free_without": [
            "Ask Claude Desktop (your plan) to run the AI-visibility checks and propose fixes through the tool",
        ],
    },
    {
        "id": "perplexity", "name": "Perplexity API", "category": "AI", "key_ref": ai.PERPLEXITY_KEY,
        "key_label": "Perplexity API key", "signup": "https://www.perplexity.ai/account/api",
        "billing": "Prepaid credits; not topping up acts as a hard stop.", "suggested_cap": 2,
        "adds": ["Automatic AI-visibility checks on Perplexity (~$0.003 each, Fast Search)"],
        "free_without": ["Ask Perplexity yourself and paste the answer on the AI visibility screen"],
    },
]
BY_ID = {a["id"]: a for a in ADDONS}


class AddonError(ValueError):
    pass


def _get(addon_id: str) -> dict:
    if addon_id not in BY_ID:
        raise AddonError(f"Unknown add-on {addon_id!r}.")
    return BY_ID[addon_id]


def status(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for a in ADDONS:
        b = paid.budget(conn, a["id"], a["key_ref"])
        row = {k: v for k, v in a.items() if k != "key_ref"}
        row.update(connected=b["configured"], cap_usd=b["cap_usd"], spent_usd=b["spent_usd"],
                   remaining_usd=b["remaining_usd"], month=b["month"],
                   active=b["configured"] and b["cap_usd"] > 0)
        if a["id"] == "anthropic":
            s = ai.settings()
            row["settings"] = s
            row["models"] = [{"id": m, "label": v["label"], "per_check_usd": ai.estimate_check(m),
                              "per_draft_usd": ai.estimate_draft(m)} for m, v in ai.CLAUDE_MODELS.items()]
        out.append(row)
    return out


def connect(conn: sqlite3.Connection, addon_id: str, key: str, *, actor: str) -> None:
    a = _get(addon_id)
    key = (key or "").strip()
    if addon_id == "dataforseo":
        key = paid.parse_auth(key)
    elif len(key) < 10:
        raise AddonError("That doesn't look like an API key.")
    vault.put(a["key_ref"], key)
    audit.log(conn, "addon.connect", actor=actor, detail={"addon": addon_id})


def disconnect(conn: sqlite3.Connection, addon_id: str, *, actor: str) -> None:
    a = _get(addon_id)
    vault.delete(a["key_ref"])
    audit.log(conn, "addon.disconnect", actor=actor, detail={"addon": addon_id})


def set_cap(conn: sqlite3.Connection, addon_id: str, usd: float, *, actor: str) -> dict:
    a = _get(addon_id)
    return paid.set_cap(conn, usd, actor=actor, provider=addon_id, key_ref=a["key_ref"])


def test(conn: sqlite3.Connection, addon_id: str) -> dict:
    """Check the key works with a free (or near-free) call."""
    _get(addon_id)
    if addon_id == "dataforseo":
        from . import dfs

        bal = dfs.balance(conn)
        return {"ok": True, "message": f"Connected. Account balance: ${bal:.2f}." if bal is not None else "Connected."}
    if addon_id == "anthropic":
        client = ai._client()
        client.models.retrieve(ai.settings()["model"])  # free: confirms the key and the model
        return {"ok": True, "message": f"Connected. Model: {ai.settings()['model']}."}
    if addon_id == "perplexity":
        if not vault.get(ai.PERPLEXITY_KEY):
            raise AddonError("Perplexity is not connected.")
        return {"ok": True, "message": "Key saved. The first check will confirm it (Perplexity has no free test call)."}
    raise AddonError(addon_id)
