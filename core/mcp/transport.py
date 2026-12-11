"""M21 (MCP-1): the two ways a JSON-RPC message reaches a server.

stdio: one process hx starts from an argv the sandbox already wrapped
(core/egress.server_argv), in a process group of its own, registered so a
crash cannot orphan it (M20). One JSON object per line; stderr is the log.

streamable HTTP: one POST per message, answered with JSON or a short SSE
stream; hx's own connection (not the egress proxy), with no redirects
followed and the address checked before connecting.

Book: 2.6 (MCP and connectors).
"""
from __future__ import annotations

import asyncio
import base64
import collections
import contextlib
import ipaddress
import itertools
import json
import socket
from asyncio.subprocess import PIPE
from pathlib import Path
from urllib.parse import urlsplit

MODERN = "2026-07-28"


class McpError(Exception):
    """A JSON-RPC error from the server: its words, so marked as data."""

    def __init__(self, code: int, message: str, data=None):
        super().__init__(f"{message} ({code})")
        self.code, self.message, self.data = code, message, data


class ServerGone(Exception):
    """The server exited, or its stream ended, with a call pending."""

    def __init__(self, name: str, tail=()):
        super().__init__(f"{name} exited")
        self.name, self.tail = name, list(tail)


class Refused(Exception):
    """hx will not start or reach this server, and says why."""


class SessionExpired(Exception):
    """Legacy HTTP: the server forgot our Mcp-Session-Id. Connect again, once."""


# ---------- stdio ------------------------------------------------------------------

class StdioTransport:
    """One server process. hx owns its process group from birth."""

    LINE_MAX = 16 * 2**20                     # one message; a bigger one is a protocol error

    def __init__(self, argv: list[str], env: dict, cwd: Path, *, name: str):
        self.argv, self.env, self.cwd, self.name = list(argv), dict(env), Path(cwd), name
        self.ids = itertools.count(1)
        self.pending: dict[int, asyncio.Future] = {}
        self.notices: list[dict] = []         # list_changed, progress: recorded, not acted on
        self.on_notice = None                 # fn(msg): the session's recorder and the TUI
        self.stderr = collections.deque(maxlen=40)
        self.junk = 0                         # non-JSON lines on stdout
        self.proc = None
        self.version = None

    async def start(self) -> int:
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv, stdin=PIPE, stdout=PIPE, stderr=PIPE, env=self.env,
            cwd=str(self.cwd), start_new_session=True, limit=self.LINE_MAX)
        self.reader = asyncio.create_task(self._read())
        self.errors = asyncio.create_task(self._drain())
        return self.proc.pid                  # the session registers it (M20's reaper)

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def _read(self) -> None:
        try:
            while line := await self.proc.stdout.readline():
                try:
                    msg = json.loads(line)
                except ValueError:
                    self.junk += 1            # a server that prints to stdout: counted, shown
                    continue
                if not isinstance(msg, dict):
                    self.junk += 1
                    continue
                if "id" in msg and ("result" in msg or "error" in msg):
                    fut = self.pending.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif "method" in msg and "id" in msg:
                    await self._answer(msg)   # the server asked US something
                elif "method" in msg:
                    self._notice(msg)
        except (asyncio.LimitOverrunError, ValueError):
            self.junk += 1
        except (ConnectionError, BrokenPipeError):
            pass
        finally:                              # EOF: every waiter learns the server is gone
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.proc.wait(), 1.0)
            await asyncio.sleep(0)            # let the last stderr lines land
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(ServerGone(self.name, list(self.stderr)))
            self.pending.clear()

    def _notice(self, msg: dict) -> None:
        self.notices.append(msg)
        if self.on_notice is not None:
            with contextlib.suppress(Exception):
                self.on_notice(msg)

    async def _answer(self, msg: dict) -> None:
        """hx declares no client capabilities, so the only request it serves is
        ping. Sampling, roots and elicitation get 'method not found'."""
        if msg["method"] == "ping":
            await self._send({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        else:
            self._notice({"method": msg["method"], "refused": True})
            await self._send({"jsonrpc": "2.0", "id": msg["id"],
                              "error": {"code": -32601, "message": "hx does not offer this"}})

    async def _drain(self) -> None:
        with contextlib.suppress(Exception):
            while line := await self.proc.stderr.readline():
                self.stderr.append(line.decode(errors="replace").rstrip()[:500])

    async def _send(self, msg: dict) -> None:
        if not self.alive:
            raise ServerGone(self.name, list(self.stderr))
        try:
            self.proc.stdin.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
            await self.proc.stdin.drain()
        except (ConnectionError, BrokenPipeError) as exc:
            raise ServerGone(self.name, list(self.stderr)) from exc

    async def notify(self, method: str, params: dict | None = None) -> None:
        await self._send({"jsonrpc": "2.0", "method": method,
                          **({"params": params} if params else {})})

    async def request(self, method: str, params: dict, *, timeout: float) -> dict:
        rid = next(self.ids)
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            msg = await asyncio.wait_for(fut, timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self.pending.pop(rid, None)       # an Esc lands here too (M11's cancel scope)
            with contextlib.suppress(Exception):
                await self.notify("notifications/cancelled",
                                  {"requestId": rid, "reason": "cancelled by hx"})
            raise
        if "error" in msg:
            e = msg["error"] if isinstance(msg["error"], dict) else {}
            raise McpError(int(e.get("code", 0) or 0), str(e.get("message", "")), e.get("data"))
        return msg.get("result") or {}

    async def close(self, grace: float = 2.0) -> str:
        """The spec's order: EOF on stdin, then the group. Measured: both real
        servers exit within 5 ms of EOF, so the ladder rarely gets past step one."""
        from ..sandbox import kill_group
        if self.proc is None:
            return "never started"
        if self.proc.returncode is None:
            with contextlib.suppress(Exception):
                self.proc.stdin.close()
            try:
                await asyncio.wait_for(self.proc.wait(), grace)
                how = "eof"
            except asyncio.TimeoutError:
                await asyncio.to_thread(kill_group, self.proc.pid)   # SIGTERM, 0.15 s, SIGKILL
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.proc.wait(), 2.0)
                how = "killed"
        else:
            how = "already exited"
        # The leader is gone; anything it left in its group goes with it.
        await asyncio.to_thread(kill_group, self.proc.pid)
        for t in (self.reader, self.errors):
            t.cancel()
        return how


# ---------- streamable HTTP ----------------------------------------------------------

def header_safe(value: str) -> str:
    """A header value must be visible ASCII; anything else travels as base64."""
    if value.isascii() and value.isprintable():
        return value
    return "=?base64?" + base64.b64encode(value.encode()).decode() + "?="


class HttpTransport:
    def __init__(self, url: str, headers: dict, *, timeout: float, name: str):
        import httpx
        self.url, self.extra, self.name = url, dict(headers), name
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=10.0),
                                      follow_redirects=False, trust_env=False)
        self.ids = itertools.count(1)
        self.session_id = None                # legacy only
        self.version = None                   # set by McpClient.connect
        self.notices: list[dict] = []
        self.on_notice = None
        self.stderr: list[str] = []           # nothing to read: a remote server has no stderr
        self.junk = 0
        self.alive = True

    def _headers(self, method: str, params: dict) -> dict:
        h = {"Accept": "application/json, text/event-stream",
             "Content-Type": "application/json", **self.extra}
        if self.version and self.version >= "2025-06-18":     # ISO dates compare as strings
            h["MCP-Protocol-Version"] = self.version
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        if self.version == MODERN:
            h["Mcp-Method"] = method
            if method == "tools/call":
                h["Mcp-Name"] = header_safe(str(params.get("name", "")))
        return h

    async def request(self, method: str, params: dict, *, timeout: float) -> dict:
        import httpx
        rid = next(self.ids)
        body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        try:
            async with self.http.stream("POST", self.url, json=body,
                                        headers=self._headers(method, params)) as r:
                if r.status_code == 404 and self.session_id:
                    self.session_id = None
                    raise SessionExpired(self.name)
                if 300 <= r.status_code < 400:
                    raise McpError(-r.status_code, "redirect not followed: "
                                   f"{r.headers.get('location', '?')}")
                if method == "initialize" and r.headers.get("mcp-session-id"):
                    self.session_id = r.headers["mcp-session-id"]
                if r.headers.get("content-type", "").startswith("text/event-stream"):
                    msg = await asyncio.wait_for(self._final_event(r, rid), timeout)
                else:
                    await r.aread()
                    if r.status_code >= 400:
                        raise McpError(-r.status_code, f"HTTP {r.status_code}", r.text[:300])
                    msg = r.json()
        except httpx.TransportError as exc:
            raise ServerGone(self.name, [f"{type(exc).__name__}: {exc}"]) from exc
        if not isinstance(msg, dict):
            raise McpError(-32700, "the response is not a JSON object")
        if "error" in msg:
            e = msg["error"] if isinstance(msg["error"], dict) else {}
            raise McpError(int(e.get("code", 0) or 0), str(e.get("message", "")), e.get("data"))
        return msg.get("result") or {}

    async def _final_event(self, r, rid: int) -> dict:
        data = []
        async for line in r.aiter_lines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "" and data:          # a blank line ends one event
                try:
                    msg = json.loads("\n".join(data))
                except ValueError:
                    self.junk += 1
                    data = []
                    continue
                data = []
                if msg.get("id") == rid:
                    return msg
                if "method" in msg and "id" not in msg:
                    self.notices.append(msg)   # progress, before the answer
                    if self.on_notice is not None:
                        with contextlib.suppress(Exception):
                            self.on_notice(msg)
        if data:
            msg = json.loads("\n".join(data))
            if msg.get("id") == rid:
                return msg
        raise ServerGone(self.name, ["the stream ended without a response"])

    async def notify(self, method: str, params: dict | None = None) -> None:
        import httpx
        msg = {"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})}
        try:
            r = await self.http.post(self.url, json=msg,
                                     headers=self._headers(method, params or {}))
        except httpx.TransportError as exc:
            raise ServerGone(self.name, [str(exc)]) from exc
        if r.status_code not in (200, 202, 204):
            raise McpError(-r.status_code, f"notification refused: HTTP {r.status_code}")

    async def close(self, grace: float = 2.0) -> str:
        import httpx
        if self.session_id:                    # legacy: tell the server we are done
            with contextlib.suppress(httpx.HTTPError, Exception):
                await self.http.delete(self.url, headers={"Mcp-Session-Id": self.session_id,
                                                          **self.extra}, timeout=grace)
        await self.http.aclose()
        self.alive = False
        return "closed"


def check_host(url: str, source: str) -> None:
    """Checked when the server connects. A project's server may not reach this
    machine or its network; nobody's may reach a link-local address (cloud
    metadata lives at 169.254.169.254)."""
    host = urlsplit(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError as exc:
        raise Refused(f"{host} does not resolve ({exc})") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise Refused(f"{host} resolves to {ip}, which no MCP server may use")
        if (ip.is_loopback or ip.is_private) and source == "project":
            raise Refused(f"{host} resolves to {ip}: a project's server may not point at "
                          "this machine or its network")
