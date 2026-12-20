"""Every check discipline can be used as a filter from Claude (MCP), and every one maps to a dashboard area."""

from typing import get_args

from scc import insights, mcp_server
from scc.checks import CATALOG


def test_disciplines_in_sync():
    ds = {c.discipline for c in CATALOG.values()}
    assert ds == set(get_args(mcp_server.Discipline))
    mapped = {d for _, _, group in insights.AREAS for d in group}
    assert ds <= mapped
