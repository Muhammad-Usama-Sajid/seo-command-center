from __future__ import annotations

import struct

from scc import app


def test_icon_is_a_valid_multi_size_ico(tmp_path):
    path = app.write_icon(tmp_path / "x.ico")
    data = path.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind, count) == (0, 1, 6)
    for i in range(count):
        w, h, _, _, planes, bpp, size, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i: 22 + 16 * i])
        assert data[offset:offset + 8] == b"\x89PNG\r\n\x1a\n" and planes == 1 and bpp == 32
    assert len(data) < 20_000


def test_shortcut_targets(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    names = [(lnk.name, args) for lnk, args in app.shortcut_targets()]
    assert names == [("SEO Command Center.lnk", "-m scc.app"),
                     ("SEO Command Center (practice).lnk", "-m scc.app --demo"),
                     ("SEO Command Center.lnk", "-m scc.app")]
