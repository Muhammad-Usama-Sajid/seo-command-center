"""The one interface every site type plugs into (master plan: six operations).

The engine never cares whether a site is WordPress or custom; only the adapter does.
Adapters are only ever called by the approval queue (scc.proposals) after a human
approved the change. Agents and the MCP server never get an adapter.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

# SEO fields an adapter may be asked to change, and what they mean.
SEO_FIELDS = {
    "title": "the <title> / SEO title",
    "meta_description": "meta description",
    "canonical": "canonical URL",
    "robots_meta": "robots meta, e.g. 'noindex, follow' (empty string = default)",
    "schema_jsonld": "JSON-LD structured data (JSON object or list)",
    "h1": "visible main heading",
    "new_post": "a new blog post (title, description, slug, body)",
    "internal_link": "one internal link added around existing text (anchor -> target)",
    "redirect": "HTTP redirect from a broken URL to a live page",
}


class AdapterError(RuntimeError):
    pass


class NotSupported(AdapterError):
    pass


@dataclass
class PageRef:
    url: str
    source: str  # file path, post id ... whatever the adapter uses to find it again


@dataclass
class PageContent:
    ref: PageRef
    fields: dict = field(default_factory=dict)  # current values of SEO_FIELDS keys that exist


@dataclass
class ChangeResult:
    rollback_ref: dict          # everything rollback() needs; stored on the proposal
    external_ref: str | None    # commit sha, post id, PR url ...
    detail: str = ""
    live: bool = True           # False: applied, but visitors don't see it yet (local commit, WP draft)
    live_note: str = ""         # what the owner must do to make it live


class SiteAdapter(ABC):
    name = "base"

    @abstractmethod
    def list_pages(self) -> list[PageRef]: ...

    @abstractmethod
    def get_page(self, url: str) -> PageContent: ...

    @abstractmethod
    def update_seo_fields(self, url: str, fields: dict, *, message: str) -> ChangeResult: ...

    def create_draft(self, *, title: str, body: str, fields: dict, message: str,
                     slug: str | None = None, meta: dict | None = None) -> ChangeResult:
        raise NotSupported(f"{self.name} adapter cannot create drafts yet")

    def page_bodies(self) -> list[tuple[str, str, str]]:
        """[(url_path, title, body_markdown)] for internal-link suggestions."""
        raise NotSupported(f"{self.name} adapter cannot read page bodies yet")

    def add_internal_link(self, url: str, anchor: str, target_path: str, *, message: str) -> ChangeResult:
        raise NotSupported(f"{self.name} adapter cannot insert internal links yet")

    def add_redirect(self, from_path: str, to: str, status: int, *, message: str) -> ChangeResult:
        raise NotSupported(f"{self.name} adapter cannot add redirects yet")

    def publish(self, ref: dict) -> ChangeResult:
        raise NotSupported(f"{self.name} adapter has no separate publish step")

    @abstractmethod
    def rollback(self, rollback_ref: dict, *, message: str) -> ChangeResult: ...
