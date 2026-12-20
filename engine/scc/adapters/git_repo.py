"""Custom-site adapter: content lives as Markdown/MDX files with YAML frontmatter in a Git repo.

Publishing an approved change = one commit on a work branch, merged into the site's
branch (and pushed, if configured), so the host rebuilds. Rollback = `git revert`.

Site config (sites.config JSON), e.g. for the Astro site starter:
{
  "adapter": "git",
  "repo_path": "C:/Users/me/sites/agency",
  "branch": "main",
  "push": false,
  "routes": [
    {"dir": "src/content/pages", "url": "/{slug}/"},
    {"dir": "src/content/blog",  "url": "/blog/{slug}/"}
  ],
  "field_map": {"title": "title", "meta_description": "description", "canonical": "canonical",
                "robots_meta": "robots", "schema_jsonld": "schema", "h1": "heading"}
}
A file named index.md maps to the route with an empty slug ("/" or "/blog/").
"""

from __future__ import annotations

import json
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from .. import frontmatter
from .base import AdapterError, ChangeResult, PageContent, PageRef, SiteAdapter

CONTENT_EXT = (".md", ".mdx", ".markdown")
DEFAULT_FIELD_MAP = {"title": "title", "meta_description": "description", "canonical": "canonical",
                     "robots_meta": "robots", "schema_jsonld": "schema", "h1": "heading"}
AUTHOR = ["-c", "user.name=SEO Command Center", "-c", "user.email=seo-command-center@localhost"]


@contextmanager
def _content_errors(rel: str):
    """Turn "this file cannot be edited safely" into a normal, reportable publishing failure."""
    try:
        yield
    except frontmatter.FrontmatterError as exc:
        raise AdapterError(f"{rel}: {exc}") from None
    except UnicodeDecodeError:
        raise AdapterError(f"{rel} is not saved as UTF-8; re-save it as UTF-8 and publish again") from None


def _read(path: Path) -> str:
    """Read without newline translation so CRLF files stay CRLF."""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


class GitRepoAdapter(SiteAdapter):
    name = "git"

    def __init__(self, config: dict):
        try:
            self.repo = Path(config["repo_path"]).resolve()
        except KeyError:
            raise AdapterError("git adapter needs repo_path in the site config") from None
        if not (self.repo / ".git").exists():
            raise AdapterError(f"{self.repo} is not a Git repository")
        self.branch = config.get("branch", "main")
        self.push = bool(config.get("push", False))
        self.remote = config.get("remote", "origin")
        self.routes = config.get("routes") or [{"dir": "src/content/pages", "url": "/{slug}/"}]
        self.field_map = {**DEFAULT_FIELD_MAP, **(config.get("field_map") or {})}
        self.blog_dir = config.get("blog_dir")
        # Netlify / Cloudflare Pages "_redirects" format; Astro copies public/ to the site root.
        self.redirects_file = config.get("redirects_file", "public/_redirects")
        self.site_url = config.get("site_url")
        # True when the site is served straight from this working copy (local preview, the demo).
        self.live_from_repo = bool(config.get("live_from_repo", False))

    # ------------------------------------------------------------------ git helpers

    def _git(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(["git", *AUTHOR, *args], cwd=self.repo, capture_output=True, text=True,
                              encoding="utf-8")
        if check and proc.returncode != 0:
            raise AdapterError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
        return proc.stdout.strip()

    def _require_clean_base(self) -> None:
        current = self._git("rev-parse", "--abbrev-ref", "HEAD")
        if current != self.branch:
            raise AdapterError(f"site repo is on branch {current!r}, expected {self.branch!r}; "
                               "switch back before publishing")
        if self._git("status", "--porcelain"):
            raise AdapterError("site repo has uncommitted changes; commit or stash them first "
                               "(the tool will not mix its changes with yours)")
        if self.push:
            self._sync_with_remote()

    def _sync_with_remote(self) -> None:
        """Before publishing to a remote: take in commits made elsewhere (for example an edit on GitHub),
        so the push is not rejected. Only ever fast-forwards; refuses when the histories have diverged."""
        proc = subprocess.run(["git", "ls-remote", "--heads", self.remote, self.branch], cwd=self.repo,
                              capture_output=True, text=True, encoding="utf-8")
        if proc.returncode != 0:
            raise AdapterError(f"cannot reach the site's Git remote {self.remote!r} (offline, or access was "
                               f"revoked?): {proc.stderr.strip()[:200]}")
        if not proc.stdout.strip():
            return  # the branch does not exist on the remote yet; the first push creates it
        pull = subprocess.run(["git", *AUTHOR, "pull", "-q", "--ff-only", self.remote, self.branch], cwd=self.repo,
                              capture_output=True, text=True, encoding="utf-8")
        if pull.returncode != 0:
            raise AdapterError(f"the site repo and its remote have both changed and cannot be combined "
                               f"automatically. Open {self.repo} and run `git pull` to sort it out, then publish "
                               f"again. git said: {pull.stderr.strip()[:200]}")

    # ------------------------------------------------------------------ mapping

    def _route_url(self, route: dict, rel: Path) -> str:
        slug = rel.with_suffix("").as_posix()
        if slug == "index":
            slug = ""
        elif slug.endswith("/index"):
            slug = slug[: -len("/index")]
        url = route["url"].replace("{slug}", slug)
        while "//" in url:
            url = url.replace("//", "/")
        return url

    def list_pages(self) -> list[PageRef]:
        out = []
        for route in self.routes:
            base = self.repo / route["dir"]
            if not base.is_dir():
                continue
            for f in sorted(base.rglob("*")):
                if f.suffix.lower() in CONTENT_EXT and f.is_file():
                    out.append(PageRef(url=self._route_url(route, f.relative_to(base)),
                                       source=f.relative_to(self.repo).as_posix()))
        return out

    def _find(self, url: str) -> PageRef:
        path = urlsplit(url).path or "/"
        if not path.endswith("/") and "." not in path.rsplit("/", 1)[-1]:
            path += "/"
        for ref in self.list_pages():
            if ref.url == path or ref.url.rstrip("/") == path.rstrip("/"):
                return ref
        raise AdapterError(f"no content file in {self.repo.name} maps to {path} "
                           f"(routes: {[r['dir'] for r in self.routes]})")

    # ------------------------------------------------------------------ operations

    def get_page(self, url: str) -> PageContent:
        ref = self._find(url)
        with _content_errors(ref.source):
            data = frontmatter.read(_read(self.repo / ref.source))
        fields = {f: data[k] for f, k in self.field_map.items() if k in data}
        return PageContent(ref=ref, fields=fields)

    def update_seo_fields(self, url: str, fields: dict, *, message: str) -> ChangeResult:
        unknown = set(fields) - set(self.field_map)
        if unknown:
            raise AdapterError(f"fields not supported by this site: {sorted(unknown)}")
        self._require_clean_base()
        ref = self._find(url)
        path = self.repo / ref.source
        with _content_errors(ref.source):
            original = _read(path)
            before = frontmatter.read(original)
            text = original
            for f, value in fields.items():
                text = frontmatter.set_key(text, self.field_map[f], value)
        if text == original:
            raise AdapterError("the change makes no difference to the file")
        previous = {f: before.get(self.field_map[f]) for f in fields}
        sha, pushed = self._commit_file(ref.source, text, message)
        return self._result({"commit": sha, "file": ref.source, "previous": previous, "applied": dict(fields)},
                            sha, pushed, f"{ref.source} @ {sha[:10]}")

    def _result(self, rollback_ref: dict, sha: str, pushed: bool, detail: str) -> ChangeResult:
        live = pushed or self.live_from_repo
        note = "" if live else ("committed in the site repo but not pushed: your host only sees it after "
                                "`git push` (or turn on pushing: seo site connect-git ... --push)")
        return ChangeResult(rollback_ref=rollback_ref, external_ref=sha,
                            detail=detail + (" (pushed)" if pushed else "" if live else " (local commit only)"),
                            live=live, live_note=note)

    def _publish_commit(self, message: str, make_commit, *, new_file: str | None = None) -> tuple[str, bool]:
        """Run make_commit() on a throwaway branch and publish the result, all or nothing.

        The push (when configured) happens BEFORE the local site branch moves. If anything fails, the
        commit, the push or a hook, the site branch is exactly where it was, the remote is untouched,
        and the same proposal can simply be published again.
        """
        work = f"scc/{message.split(':', 1)[0].strip().lower().replace(' ', '-').replace('#', '')}"
        work = "".join(c for c in work if c.isalnum() or c in "/-_.") or "scc/change"
        self._git("checkout", "-q", "-B", work)
        try:
            make_commit()
            sha = self._git("rev-parse", "HEAD")
            pushed = False
            if self.push:
                self._git("push", "-q", self.remote, f"{sha}:refs/heads/{self.branch}")
                pushed = True
            self._git("checkout", "-q", self.branch)
            self._git("merge", "-q", "--ff-only", work)
        except AdapterError:
            self._git("revert", "--abort", check=False)
            self._git("checkout", "-q", "-f", self.branch, check=False)
            if new_file:
                self._git("clean", "-q", "-f", "--", new_file, check=False)
            raise
        finally:
            self._git("branch", "-q", "-D", work, check=False)
        return sha, pushed

    def apply_branch(self, branch: str, commit: str, *, message: str) -> ChangeResult:
        """Publish an approved code change prepared on its own branch (scc.fixer): its changes land on the site
        branch as ONE commit (squash), so rollback is a plain `git revert`. Refuses when the branch moved after
        it was reviewed, so what goes live is exactly the diff that was approved."""
        self._require_clean_base()
        head = self._git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False)
        if not head:
            raise AdapterError(f"branch {branch} no longer exists in {self.repo}; make the fixes again")
        if head != commit:
            raise AdapterError(f"branch {branch} changed after it was reviewed (now {head[:10]}, approved "
                               f"{commit[:10]}); not publishing something you did not see. Make the fixes again.")

        def make_commit() -> None:
            proc = subprocess.run(["git", *AUTHOR, "merge", "--squash", "-q", commit], cwd=self.repo,
                                  capture_output=True, text=True, encoding="utf-8")
            if proc.returncode != 0:
                self._git("reset", "-q", "--hard", check=False)
                raise AdapterError("the fixes no longer apply cleanly: the site's code changed since they were made. "
                                   f"Make the fixes again. git said: {(proc.stderr or proc.stdout).strip()[:300]}")
            if not self._git("status", "--porcelain"):
                raise AdapterError("these fixes are already in the site's code; nothing to publish")
            self._git("commit", "-q", "-m", message)

        sha, pushed = self._publish_commit(message, make_commit)
        self._git("branch", "-q", "-D", branch, check=False)  # its changes are on the site branch now
        files = [f for f in self._git("show", "--name-only", "--pretty=format:", sha).splitlines() if f.strip()]
        return self._result({"commit": sha, "branch": branch}, sha, pushed,
                            f"{len(files)} file(s) changed @ {sha[:10]}")

    def _commit_file(self, rel: str, text: str, message: str) -> tuple[str, bool]:
        """Write one file and publish it as one commit (see _publish_commit)."""
        path = (self.repo / rel).resolve()
        if self.repo not in path.parents:
            raise AdapterError(f"refusing to write outside the site repository: {rel}")
        is_new = not path.exists()

        def make_commit() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            self._git("add", "--", rel)
            self._git("commit", "-q", "-m", message)

        return self._publish_commit(message, make_commit, new_file=rel if is_new else None)

    def page_bodies(self) -> list[tuple[str, str, str]]:
        out = []
        for ref in self.list_pages():
            text = _read(self.repo / ref.source)
            try:
                data = frontmatter.read(text)
                body = frontmatter.body_of(text)
            except frontmatter.FrontmatterError:
                continue
            if data.get("draft") is True or "noindex" in str(data.get("robots", "")).lower():
                continue
            out.append((ref.url, str(data.get(self.field_map["title"]) or ""), body))
        return out

    def add_internal_link(self, url: str, anchor: str, target_path: str, *, message: str) -> ChangeResult:
        from .. import links

        self._require_clean_base()
        ref = self._find(url)
        with _content_errors(ref.source):
            text = _read(self.repo / ref.source)
            body = frontmatter.body_of(text)
        if links.links_to(body, target_path):
            raise AdapterError(f"{ref.source} already links to {target_path}")
        span = links.find_anchor(body, anchor)
        if not span:
            raise AdapterError(f"{ref.source}: anchor text {anchor!r} not found (outside headings/links/code)")
        matched = body[span[0]:span[1]]
        link = f"[{matched}]({target_path})"
        new_body = body[:span[0]] + link + body[span[1]:]
        sha, pushed = self._commit_file(ref.source, frontmatter.replace_body(text, new_body), message)
        return self._result({"commit": sha, "file": ref.source, "link": link, "anchor_text": matched},
                            sha, pushed, f"link [{anchor}]({target_path}) in {ref.source} @ {sha[:10]}")

    def add_static_file(self, rel: str, text: str, *, message: str) -> ChangeResult:
        self._require_clean_base()
        if ".." in rel.replace("\\", "/").split("/"):
            raise AdapterError("path must stay inside the repository")
        if (self.repo / rel).exists():
            raise AdapterError(f"{rel} already exists")
        sha, pushed = self._commit_file(rel, text, message)
        return self._result({"commit": sha, "file": rel}, sha, pushed, f"{rel} @ {sha[:10]}")

    def add_redirect(self, from_path: str, to: str, status: int, *, message: str) -> ChangeResult:
        from urllib.parse import urlsplit

        self._require_clean_base()
        if not from_path.startswith("/") or any(c.isspace() for c in from_path + to):
            raise AdapterError("redirect paths must start with / and contain no spaces")
        try:
            self._find(from_path)
        except AdapterError:
            pass
        else:
            raise AdapterError(f"{from_path} is still a page in this repo; redirecting it would hide it")
        if self.site_url and to.startswith("http") and urlsplit(to).hostname == urlsplit(self.site_url).hostname:
            to = urlsplit(to).path or "/"
        path = self.repo / self.redirects_file
        current = _read(path) if path.exists() else ""
        for line in current.splitlines():
            parts = line.split()
            if parts and not parts[0].startswith("#") and parts[0].rstrip("/") == from_path.rstrip("/"):
                raise AdapterError(f"{self.redirects_file} already has a rule for {from_path}: {line.strip()}")
        newline = "\r\n" if "\r\n" in current else "\n"
        if current and not current.endswith("\n"):
            current += newline
        line = f"{from_path} {to} {status}"
        text = current + line + newline
        sha, pushed = self._commit_file(self.redirects_file, text, message)
        return self._result({"commit": sha, "file": self.redirects_file, "redirect_line": line}, sha, pushed,
                            f"{from_path} -> {to} ({status}) in {self.redirects_file} @ {sha[:10]}")

    def _blog_dir(self) -> str:
        if self.blog_dir:
            return self.blog_dir
        for r in self.routes:
            if "/blog/" in r["url"]:
                return r["dir"]
        raise AdapterError("no blog folder configured (add a route like src/content/blog=/blog/{slug}/)")

    def create_draft(self, *, title: str, body: str, fields: dict, message: str,
                     slug: str | None = None, meta: dict | None = None) -> ChangeResult:
        """Add a new post file. On a Git site the approved post is published by this commit."""
        from datetime import date as _date

        meta = meta or {}
        slug = slug or "post"
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise AdapterError(f"invalid post slug {slug!r}: use lowercase letters, digits and hyphens")
        self._require_clean_base()
        rel = f"{self._blog_dir().rstrip('/')}/{slug}.md"
        if (self.repo / rel).exists():
            raise AdapterError(f"{rel} already exists; choose another slug")
        fm = {"title": title, self.field_map["meta_description"]: fields.get("meta_description") or None,
              "pubDate": _date.today().isoformat(), "author": meta.get("author", "default"),
              "draft": False, "tags": meta.get("tags") or []}
        faq = meta.get("faq") or []
        if faq:
            fm[self.field_map["schema_jsonld"]] = {
                "@context": "https://schema.org", "@type": "FAQPage",
                "mainEntity": [{"@type": "Question", "name": f["q"],
                                "acceptedAnswer": {"@type": "Answer", "text": f["a"]}} for f in faq]}
        text = "---\n" + "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in fm.items()
                                 if v is not None) + "---\n\n" + body.strip() + "\n"
        if faq:
            text += "\n## Frequently asked questions\n" + "".join(f"\n### {f['q']}\n\n{f['a']}\n" for f in faq)
        frontmatter.read(text)  # must parse back
        sha, pushed = self._commit_file(rel, text, message)
        return self._result({"commit": sha, "file": rel}, sha, pushed, f"new post {rel} @ {sha[:10]}")

    def rollback(self, rollback_ref: dict, *, message: str) -> ChangeResult:
        """Undo a published change. A plain `git revert` keeps the file exactly as it was; if a later
        change touched nearby lines (revert conflict), undo only what this change did instead."""
        try:
            return self._revert(rollback_ref, message=message)
        except AdapterError as exc:
            if "applied" in rollback_ref:
                return self._undo_fields(rollback_ref, message, exc)
            if "link" in rollback_ref:
                return self._undo_text(rollback_ref, message, exc, rollback_ref["link"], rollback_ref["anchor_text"])
            if "redirect_line" in rollback_ref:
                return self._undo_redirect(rollback_ref, message, exc)
            raise

    def _undo_fields(self, ref: dict, message: str, cause: Exception) -> ChangeResult:
        rel = ref["file"]
        if not (self.repo / rel).is_file():
            raise AdapterError(f"{rel} no longer exists; nothing to roll back. ({cause})") from None
        with _content_errors(rel):
            text = _read(self.repo / rel)
            data = frontmatter.read(text)
        for f, applied in ref["applied"].items():
            key = self.field_map[f]
            if data.get(key) != applied:
                raise AdapterError(f"{rel}: '{key}' was changed after this proposal was published "
                                   f"(now {data.get(key)!r}); not overwriting someone's edit. ({cause})") from None
        with _content_errors(rel):
            for f, prev in ref["previous"].items():
                text = frontmatter.set_key(text, self.field_map[f], prev)
        sha, pushed = self._commit_file(rel, text, message)
        return ChangeResult(rollback_ref={"commit": sha}, external_ref=sha,
                            detail=f"restored {', '.join(ref['previous'])} in {rel} @ {sha[:10]}"
                                   f"{' (pushed)' if pushed else ''}")

    def _undo_text(self, ref: dict, message: str, cause: Exception, added: str, original: str) -> ChangeResult:
        rel = ref["file"]
        if not (self.repo / rel).is_file():
            raise AdapterError(f"{rel} no longer exists; nothing to roll back. ({cause})") from None
        text = _read(self.repo / rel)
        if added not in text:
            raise AdapterError(f"{rel}: the change is no longer there (edited since?). ({cause})") from None
        sha, pushed = self._commit_file(rel, text.replace(added, original, 1), message)
        return ChangeResult(rollback_ref={"commit": sha}, external_ref=sha,
                            detail=f"removed {added} from {rel} @ {sha[:10]}{' (pushed)' if pushed else ''}")

    def _undo_redirect(self, ref: dict, message: str, cause: Exception) -> ChangeResult:
        rel = ref["file"]
        if not (self.repo / rel).is_file():
            raise AdapterError(f"{rel} no longer exists; nothing to roll back. ({cause})") from None
        lines = _read(self.repo / rel).splitlines(keepends=True)
        idx = next((i for i, x in enumerate(lines) if x.strip() == ref["redirect_line"]), None)
        if idx is None:
            raise AdapterError(f"{rel}: rule {ref['redirect_line']!r} is no longer there. ({cause})") from None
        del lines[idx]
        sha, pushed = self._commit_file(rel, "".join(lines), message)
        return ChangeResult(rollback_ref={"commit": sha}, external_ref=sha,
                            detail=f"removed rule {ref['redirect_line']!r} from {rel} @ {sha[:10]}"
                                   f"{' (pushed)' if pushed else ''}")

    def _revert(self, rollback_ref: dict, *, message: str) -> ChangeResult:
        self._require_clean_base()
        sha = rollback_ref["commit"]

        def make_commit() -> None:
            proc = subprocess.run(["git", *AUTHOR, "revert", "--no-edit", sha], cwd=self.repo,
                                  capture_output=True, text=True, encoding="utf-8")
            if proc.returncode != 0:
                self._git("revert", "--abort", check=False)
                raise AdapterError(f"could not revert {sha[:10]} cleanly (the file changed since); "
                                   f"resolve by hand. git said: {proc.stderr.strip()}")
            self._git("commit", "-q", "--amend", "-m", f"{message}\n\nThis reverts commit {sha}.")

        new_sha, pushed = self._publish_commit(message, make_commit)
        return ChangeResult(rollback_ref={"commit": new_sha}, external_ref=new_sha,
                            detail=f"reverted {sha[:10]} with {new_sha[:10]}{' (pushed)' if pushed else ''}")
