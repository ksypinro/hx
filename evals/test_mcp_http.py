"""M21 (MCP-1): Streamable HTTP, both eras, against a loopback fixture.
JSON and SSE answers, a session id that expires (one reconnect), a redirect
refused, a header sent, DELETE at close. No network.
"""
import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import Budget                                  # noqa: E402
from core.context import Env                                     # noqa: E402
from core.mcp.client import McpClient                            # noqa: E402
from core.mcp.config import parse                                # noqa: E402
from core.mcp.transport import HttpTransport, McpError, Refused, check_host   # noqa: E402
from core.permissions import Permissions                         # noqa: E402
from core.session import Session                                 # noqa: E402
from core.trace import Trace, read                               # noqa: E402
from evals.fake_model import FakeModel, call, says               # noqa: E402
from evals.fixtures.mcp_http_server import start_in_thread       # noqa: E402

ENV = Env(date="2026-12-10", platform="darwin", sandbox="host")


async def connected(url, headers=None, name="docs"):
    cfg = parse(name, {"url": url, **({"headers": headers} if headers else {})},
                source="user", path="p")
    c = McpClient(cfg, HttpTransport(url, headers or {}, timeout=10, name=name))
    await c.connect()
    return c


def test_plain_json_legacy():
    url, httpd = start_in_thread([])
    try:
        async def go():
            c = await connected(url)
            tools = await c.list_tools()
            r = await c.call_tool("search_notes", {"query": "budget"})
            await c.close()
            return c, tools, r
        c, tools, r = asyncio.run(go())
        assert c.era == "legacy" and len(tools) == 5
        assert "Budget 2027" in r["content"][0]["text"]
        posts = [h for m, h in httpd.state["seen"] if m == "POST"]
        assert all("application/json" in h.get("Accept", "") and "text/event-stream"
                   in h.get("Accept", "") for h in posts)
        assert any(h.get("MCP-Protocol-Version") == "2025-06-18" for h in posts[2:])
    finally:
        httpd.shutdown()


def test_sse_and_a_session_that_expires_once():
    url, httpd = start_in_thread(["--sse", "--session", "--expire"])
    try:
        async def go():
            c = await connected(url)
            r = await c.call_tool("search_notes", {"query": "budget"})   # 404: reconnect, retry
            r2 = await c.call_tool("read_note", {"id": "n17"})
            await c.close()
            return r, r2
        r, r2 = asyncio.run(go())
        assert "Budget 2027" in r["content"][0]["text"] and not r2.get("isError")
        seen = httpd.state["seen"]
        assert any(m == "DELETE" for m, _ in seen), "no DELETE at close"
        assert any("Mcp-Session-Id" in h for m, h in seen if m == "POST")
    finally:
        httpd.shutdown()


def test_modern_era_over_http():
    url, httpd = start_in_thread(["--modern", "--sse"])
    try:
        async def go():
            c = await connected(url)
            r = await c.call_tool("search_notes", {"query": "budget"})
            await c.close()
            return c, r
        c, r = asyncio.run(go())
        assert c.era == "modern" and "Budget" in r["content"][0]["text"]
        posts = [h for m, h in httpd.state["seen"] if m == "POST"]
        assert any(h.get("Mcp-Method") == "tools/call" for h in posts)
    finally:
        httpd.shutdown()


def test_a_redirect_is_refused_and_a_header_is_sent():
    url, httpd = start_in_thread(["--redirect", "https://elsewhere.example/mcp"])
    try:
        async def go():
            try:
                await connected(url)
            except (McpError, Refused) as exc:
                return str(exc)
            return "connected"
        said = asyncio.run(go())
        assert said != "connected" and "redirect" in said.lower(), said
    finally:
        httpd.shutdown()
    url, httpd = start_in_thread(["--require-header", "Authorization: Bearer t0ken-0123456789"])
    try:
        async def go2():
            c = await connected(url, {"Authorization": "Bearer t0ken-0123456789"})
            n = len(await c.list_tools())
            await c.close()
            return n
        assert asyncio.run(go2()) == 5
    finally:
        httpd.shutdown()


def test_a_remote_server_must_not_resolve_to_this_machine_unless_it_says_so():
    try:
        check_host("https://localhost:1/mcp", "project")
    except Refused:
        pass
    else:
        raise AssertionError("a project's remote server reached loopback")
    check_host("http://127.0.0.1:1/mcp", "user")          # a person's own: allowed


def test_a_session_over_http_records_and_replays_without_the_server():
    url, httpd = start_in_thread(["--sse", "--session"])
    td = Path(tempfile.mkdtemp())
    os.environ["HX_HOME"] = str(td / "home")
    ws = td / "ws"
    ws.mkdir()
    secret = "Bearer hx-http-0123456789abcdef"
    os.environ["HX_M21_DOCS"] = secret
    cfg = parse("docs", {"url": url, "headers": {"Authorization": "${HX_M21_DOCS}"}},
                source="user", path="~/.hx/mcp.json")
    m = FakeModel([says("", call("c1", "mcp__docs__search_notes", query="budget")),
                   says("done")])
    try:
        async def go():
            s = await Session.open(ws, m, Trace(root=td / "t"), env=ENV, project_memory="",
                                   budget=Budget(tokens=None), mcp_servers={"docs": cfg},
                                   permissions=Permissions.builtin("bypass"))
            await s.send("go")
            await s.close()
            return s.trace.path
        path = asyncio.run(go())
    finally:
        httpd.shutdown()
        os.environ.pop("HX_M21_DOCS", None)
    end = read(path).of("tool_call_end")[0]
    assert end["ok"] and "Budget" in str(end["output"])
    assert secret.split()[1] not in Path(path).read_text()
    from core.replay import replay
    r = asyncio.run(replay(path))                          # the server is gone: still replays
    assert not r.divergences, r.divergences


if __name__ == "__main__":
    t0 = time.perf_counter()
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"  ok  {name}")
    print(f"mcp http: PASS  ({time.perf_counter() - t0:.1f}s)")
