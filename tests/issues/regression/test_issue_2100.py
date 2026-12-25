"""MCP tools advertise read-only annotations so Claude Desktop honors "Always allow".

GitHub Issue: https://github.com/dgunning/edgartools/issues/2100

`list_tools()` returned tools with no `annotations`, and a client reads missing hints as
read-only false and destructive true, so it prompted on every call. A tool now opts in with
`@tool(..., read_only=True)` and is advertised with `readOnlyHint=True, destructiveHint=False`;
a tool that does not opt in advertises no annotations and still prompts.

These tests moved here from tests/ai/: those files are network-marked by filename, so the
pull-request gate never ran them. Nothing here touches SEC.
"""
import pytest

from edgar.ai.mcp.server import list_tools
from edgar.ai.mcp.tools.base import TOOLS, tool

READ_ONLY_TOOLS = {
    "edgar_breakdown",
    "edgar_company",
    "edgar_compare",
    "edgar_filing",
    "edgar_fund",
    "edgar_monitor",
    "edgar_notes",
    "edgar_ownership",
    "edgar_proxy",
    "edgar_read",
    "edgar_screen",
    "edgar_search",
    "edgar_text_search",
    "edgar_trends",
}


@pytest.mark.asyncio
async def test_every_registered_tool_is_listed():
    """A new tool fails here until someone decides whether it is read-only."""
    assert {t.name for t in await list_tools()} == READ_ONLY_TOOLS


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(READ_ONLY_TOOLS))
async def test_tool_is_read_only(name):
    annotations = next(t for t in await list_tools() if t.name == name).annotations
    assert annotations.readOnlyHint is True
    assert annotations.destructiveHint is False


@pytest.mark.asyncio
async def test_only_read_only_tools_get_annotations():
    """A tool that does not opt in with read_only=True advertises no annotations."""

    @tool(name="_test_read_only", description="reads", params={}, read_only=True)
    async def read_only_tool():
        ...

    @tool(name="_test_not_read_only", description="writes", params={})
    async def writing_tool():
        ...

    try:
        advertised = {t.name: t for t in await list_tools()}
        assert advertised["_test_read_only"].annotations.readOnlyHint is True
        assert advertised["_test_not_read_only"].annotations is None
    finally:
        del TOOLS["_test_read_only"]
        del TOOLS["_test_not_read_only"]
