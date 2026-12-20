"""Site adapters. Only the approval queue (scc.proposals) may obtain one."""

from __future__ import annotations

import json
import sqlite3

from .base import AdapterError, NotSupported, SiteAdapter


def for_site(site: sqlite3.Row) -> SiteAdapter:
    config = json.loads(site["config"] or "{}")
    kind = config.get("adapter")
    if kind == "git":
        from .git_repo import GitRepoAdapter

        return GitRepoAdapter(config)
    if kind == "wordpress":
        from .wordpress import WordPressAdapter

        return WordPressAdapter(config)
    if kind is None:
        raise AdapterError(f"site {site['name']!r} has no publishing connection yet "
                           f"(custom site: seo site connect-git {site['name']} --repo <path>; "
                           f"WordPress: seo site connect-wordpress {site['name']} --username <user>)")
    raise AdapterError(f"unknown adapter {kind!r} for site {site['name']!r}")


__all__ = ["AdapterError", "NotSupported", "SiteAdapter", "for_site"]
