"""The real MCP server over stdio, driven by the real mcp client (skipped where `mcp` is not installed)."""
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")
anyio = pytest.importorskip("anyio")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "---\nname: Тестова Анна\naliases: [Анна]\nsource: poll\nsources: [chats, meetings]\nchat_folders: [Work]\n---\n\nправила\n"


def _data(res) -> dict:
    """A tool result as a dict: structured content when the server sends it, else the JSON text block."""
    assert not res.isError, res
    if res.structuredContent:
        return res.structuredContent.get("result", res.structuredContent)
    return json.loads(res.content[0].text)


async def _call(env: dict, script: list):
    params = StdioServerParameters(command=sys.executable, args=script, env=env, cwd=str(ROOT))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            prof = await s.call_tool("profile", {})
            await s.call_tool("cursor_set", {"source": "chats:Work", "value": "msg-42"})
            cur = await s.call_tool("cursor_get", {"source": "chats:Work"})
            return tools, _data(prof), _data(cur)


@pytest.mark.parametrize("script", [[str(ROOT / "bin" / "intake_mcp.py")], ["-m", "vfx_intake.intake_mcp"]])
def test_stdio_server_answers_profile_and_cursors(tmp_path, script):
    (tmp_path / "profile.md").write_text(PROFILE, encoding="utf-8")
    env = {"INTAKE_HOME": str(tmp_path), "INTAKE_LOG_DIR": str(tmp_path / "log"), "PATH": "/usr/bin:/bin"}
    tools, prof, cur = anyio.run(_call, env, script)
    assert {"profile", "open_matters", "show_findings", "gate_events", "comment_issue", "cursor_get", "cursor_set", "cursor_reset", "seen_filter", "seen_add", "save_profile", "get_finding", "decide", "due", "stats"} <= tools
    assert prof["ok"] is True and prof["name"] == "Тестова Анна" and prof["source"] == "poll"
    assert prof["sources"] == ["chats", "meetings"] and prof["chat_folders"] == ["Work"] and prof["target"] == "gate"
    assert cur["ok"] is True and cur["value"] == "msg-42"
