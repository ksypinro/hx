"""M21 (MCP-1): the protocol on top of a transport -- a probe for the modern
era, the legacy handshake, every page of tools/list, tools/call.

No SDK: an SDK's stdio client starts the server itself, and hx must start it
under the sandbox, in its own process group, with an environment hx builds
(walkthrough section 08). What is left is this.

Book: 2.6 (MCP and connectors).
"""
from __future__ import annotations

import asyncio

from .config import TOOLS_MAX, ServerConfig
from .transport import MODERN, McpError, SessionExpired

LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")   # first is what hx asks for
MODERN_ERRORS = {-32020, -32021, -32022}      # codes only a modern server sends (Book 2.6, s.11)
PROBE_S = 5.0


def client_info() -> dict:
    from ..cli import version
    return {"name": "hx", "version": version().split()[1]}


class Incompatible(Exception):
    def __init__(self, name: str, detail):
        super().__init__(f"{name}: no protocol version in common ({detail})")
        self.detail = detail


class McpClient:
    def __init__(self, cfg: ServerConfig, transport):
        self.cfg, self.t = cfg, transport
        self.era = self.version = None
        self.server_info, self.capabilities, self.instructions = {}, {}, ""

    def _meta(self) -> dict:
        return {"io.modelcontextprotocol/protocolVersion": self.version,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": client_info()}

    async def rpc(self, method: str, params: dict | None = None, *, timeout=None,
                  _again: bool = True) -> dict:
        params = dict(params or {})
        if self.era == "modern":
            params["_meta"] = {**params.get("_meta", {}), **self._meta()}
        try:
            return await self.t.request(method, params, timeout=timeout or self.cfg.timeout)
        except SessionExpired:
            if not _again:
                raise
            await self.connect()                # a legacy HTTP session expired: once
            return await self.rpc(method, params, timeout=timeout, _again=False)

    def _set_version(self, v: str) -> None:
        self.version = v
        self.t.version = v

    async def connect(self) -> None:
        self.era = "modern"
        self._set_version(MODERN)
        try:
            d = await self.rpc("server/discover", timeout=min(PROBE_S, self.cfg.start_timeout))
            if MODERN not in (d.get("supportedVersions") or []):
                raise McpError(-32022, "no common version", d.get("supportedVersions"))
            self.capabilities = d.get("capabilities") or {}
            self.server_info = d.get("serverInfo") or {}
            self.instructions = d.get("instructions") or ""
            return
        except McpError as exc:
            if exc.code in MODERN_ERRORS:       # a modern server we cannot speak to: stop here
                raise Incompatible(self.cfg.name, exc.data) from exc
        except asyncio.TimeoutError:
            pass                                # a legacy server that ignores unknown methods
        self.era = "legacy"
        self._set_version(None)
        r = await self.rpc("initialize", {"protocolVersion": LEGACY[0], "capabilities": {},
                                          "clientInfo": client_info()},
                           timeout=self.cfg.start_timeout)
        if r.get("protocolVersion") not in LEGACY:
            raise Incompatible(self.cfg.name, r.get("protocolVersion"))
        self._set_version(r["protocolVersion"])   # measured: github answers 2024-11-05
        self.capabilities = r.get("capabilities") or {}
        self.server_info = r.get("serverInfo") or {}
        self.instructions = r.get("instructions") or ""
        await self.t.notify("notifications/initialized")

    async def list_tools(self) -> list[dict]:
        if "tools" not in self.capabilities:
            return []
        out, cursor, pages = [], None, 0
        while True:                             # never assume one page (measured: one, both)
            r = await self.rpc("tools/list", {"cursor": cursor} if cursor else {},
                               timeout=self.cfg.start_timeout)
            out += [t for t in (r.get("tools") or []) if isinstance(t, dict)]
            cursor, pages = r.get("nextCursor"), pages + 1
            if not cursor or pages >= 20 or len(out) > TOOLS_MAX:
                return out

    async def call_tool(self, name: str, arguments: dict, *, timeout=None) -> dict:
        r = await self.rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        if r.get("resultType", "complete") != "complete":    # modern: input_required
            return {"isError": True, "content": [{"type": "text", "text":
                    "This tool asked for input from the user, which hx does not support."}]}
        return r

    async def close(self) -> str:
        return await self.t.close()
