"""Desktop downloads: the Save dialog offers the file's real type, and the file comes from the local API with the
session token. The API and the dialog are replaced by fakes here."""

from __future__ import annotations

import io
import json
import urllib.error

from scc import downloads
from scc.downloads import Saver, file_types, safe_filename, with_extension


def test_file_types_put_the_files_own_type_first():
    assert file_types("site-website-audit.pdf") == ("PDF document (*.pdf)", "All files (*.*)")
    assert file_types("REPORT.PDF")[0] == "PDF document (*.pdf)"
    assert file_types("a.html")[0] == "Web page (*.html)"
    assert file_types("plugin.zip")[0] == "ZIP archive (*.zip)"
    assert file_types("notes.xyz") == ("All files (*.*)",)
    assert file_types("noext") == ("All files (*.*)",)


def test_file_types_pass_pywebviews_filter_check():
    from webview.util import parse_file_type

    for f in [*downloads.FILE_TYPES.values(), downloads.ALL_FILES]:
        parse_file_type(f)  # raises ValueError on a filter pywebview would refuse


def test_with_extension_adds_it_only_when_missing():
    assert with_extension(r"C:\x\report", "a.pdf") == r"C:\x\report.pdf"
    assert with_extension(r"C:\x\report.pdf", "a.pdf") == r"C:\x\report.pdf"
    assert with_extension(r"C:\x\report.PDF", "a.pdf") == r"C:\x\report.PDF"
    assert with_extension(r"C:\x\report", "noext") == r"C:\x\report"


def test_safe_filename_keeps_only_a_plain_name():
    assert safe_filename("site-check.pdf") == "site-check.pdf"
    assert safe_filename("../../evil.pdf") == "evil.pdf"
    assert safe_filename(r"C:\Windows\evil.zip") == "evil.zip"
    assert safe_filename("") == "download"
    assert safe_filename("  ") == "download"


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener(seen: list, body: bytes = b"%PDF-1.7 fake"):
    def open_(req, timeout=None):
        seen.append(req)
        return FakeResponse(body)
    return open_


def test_saved_where_the_person_chose_with_the_right_type(tmp_path):
    seen, asked = [], []
    target = tmp_path / "my-report"

    def ask(name, types):
        asked.append((name, types))
        return str(target)  # typed without the extension
    s = Saver(4400, "tok", ask, downloads_dir=tmp_path, opener=opener(seen))
    out = s.save_download("/sites/demo/audit-report/file?pdf=true", "demo-website-audit.pdf")
    assert out == {"saved": True, "path": str(target) + ".pdf"}
    assert (tmp_path / "my-report.pdf").read_bytes() == b"%PDF-1.7 fake"
    assert asked == [("demo-website-audit.pdf", ("PDF document (*.pdf)", "All files (*.*)"))]
    req = seen[0]
    assert req.full_url == "http://127.0.0.1:4400/api/sites/demo/audit-report/file?pdf=true"
    assert req.get_header("X-scc-token") == "tok"


def test_cancelled_saves_nothing(tmp_path):
    s = Saver(4400, "tok", lambda name, types: None, downloads_dir=tmp_path, opener=opener([]))
    assert s.save_download("/setup/wp-plugin", "plugin.zip") == {"saved": False, "cancelled": True}
    assert list(tmp_path.iterdir()) == []


def test_http_error_shows_the_apis_message(tmp_path):
    def failing(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {},
                                     io.BytesIO(json.dumps({"detail": "No report yet: make one first."}).encode()))
    asked = []
    s = Saver(4400, "tok", lambda *a: asked.append(a) or "x", downloads_dir=tmp_path, opener=failing)
    assert s.save_download("/prospects/1/report", "a.html") == {"saved": False, "error": "No report yet: make one first."}
    assert asked == []  # no Save dialog for a file that does not exist


def test_only_dashboard_paths_are_fetched(tmp_path):
    seen = []
    s = Saver(4400, "tok", lambda *a: "x", downloads_dir=tmp_path, opener=opener(seen))
    for bad in ("http://evil.test/x", "//evil.test/x", "sites/x", r"\sites\x", ""):
        assert s.save_download(bad, "a.pdf") == {"saved": False, "error": "not a dashboard file"}, bad
    assert seen == []
