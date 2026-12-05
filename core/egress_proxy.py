"""M9 -- the allowlist: the sandbox's one route out, and the egress monitor.

Default-deny is the posture (core/egress.py denies all network). A real
project needs a package index or a git host, so allowed traffic gets exactly
one way out: this proxy, run by the HARNESS outside the sandbox, on a
loopback port the Seatbelt profile alone may reach. Programs find it through
HTTP(S)_PROXY in their environment; one that ignores those variables has no
route at all -- it fails closed, never open. The proxy resolves names
itself, so a sandboxed program never does DNS.

The allowlist ("host:port") comes from operator configuration -- task.json's
egress_allow -- never from the workspace: a README that says "allow
files.attacker.example" is data.

What the monitor can see, stated precisely (M9 walkthrough §10):
  plain HTTP   URL, headers and body: a known secret is refused even to an
               allowed host.
  CONNECT      host and port only. TLS hides the rest, and intercepting it
               would mean a CA inside the sandbox. The allowlist IS the
               guarantee for HTTPS: content to an allowed host is trusted.
Linux (bwrap) cannot reach a loopback port from a fresh network namespace;
a Unix socket bridged into it is the known fix and is not built.
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

MAX_HEAD = 64 * 1024
MAX_BODY = 8 * 1024 * 1024


class EgressProxy:
    def __init__(self, allow, secrets=None, trace=None, ask=None, learn=None):
        self.allow = {a.strip().lower() for a in allow if a.strip()}
        self.secrets, self.trace = secrets, trace
        # M15 (SBX-2): with someone to ask, a host off the list is a question,
        # not a 403. `ask(host, port) -> Answer`; `learn("host:port")` persists
        # an "always" to the local layer. None = M9's headless refusal.
        self.ask, self.learn = ask, learn
        self.session_allow: set[str] = set()
        self.asking: set[asyncio.Task] = set()
        self.server = None
        self.port: int | None = None
        self.log: list[dict] = []

    async def start(self) -> "EgressProxy":
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def _ask(self, host: str, port: int):
        t = asyncio.ensure_future(self.ask(host, port))
        self.asking.add(t)
        try:
            return await t
        except asyncio.CancelledError:
            if t.cancelled() and not asyncio.current_task().cancelling():
                return False                  # the command ended first: a No (H4)
            raise
        finally:
            self.asking.discard(t)

    def cancel_asks(self) -> None:
        """M15: a dialog never outlives the command that raised it."""
        for t in list(self.asking):
            t.cancel()

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            try:
                await asyncio.wait_for(self.server.wait_closed(), 2)
            except (asyncio.TimeoutError, Exception):      # noqa: BLE001
                pass
            self.server = None

    def _record(self, **ev) -> None:
        self.log.append(ev)
        if self.trace is not None:
            self.trace.emit("egress", **ev)

    @staticmethod
    async def _refuse(writer, code: int, why: str) -> None:
        body = why.encode()
        writer.write(f"HTTP/1.1 {code} Refused by hx\r\nContent-Type: text/plain\r\n"
                     f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        try:
            await writer.drain()
        finally:
            writer.close()

    async def _client(self, reader, writer) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        if len(head) > MAX_HEAD:
            return await self._refuse(writer, 431, "request head too large")
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            return await self._refuse(writer, 400, "malformed request line")
        headers = [l for l in lines[1:] if l]

        if method.upper() == "CONNECT":
            host, _, port = target.rpartition(":")
            body = b""
        else:
            u = urlsplit(target)
            if u.scheme != "http" or not u.hostname:
                return await self._refuse(writer, 400, "the proxy forwards absolute http:// URLs only")
            host, port = u.hostname, str(u.port or 80)
            n = next((int(h.split(":", 1)[1]) for h in headers
                      if h.lower().startswith("content-length:")), 0)
            if n > MAX_BODY:
                return await self._refuse(writer, 413, "request body too large")
            body = await reader.readexactly(n) if n else b""

        key = f"{host.lower()}:{port}"
        allowed = key in self.allow or key in self.session_allow
        leak = None
        if self.secrets is not None:
            leak = self.secrets.find(target + "\n" + "\n".join(headers) + "\n" +
                                     body.decode("utf-8", errors="replace"))
        answered = None
        if not allowed and not leak and self.ask is not None and port.isdigit():
            # M15. Never asked when the request carries a secret: a dialog that
            # invites "yes" to a leak is worse than a refusal.
            a = await self._ask(host.lower(), int(port))
            allowed = bool(getattr(a, "allow", a))
            answered = "yes" if allowed else "no"
            if allowed:
                self.session_allow.add(key)
                if getattr(a, "remember", False) and self.learn is not None:
                    self.learn(key)
        self._record(host=host, port=int(port) if port.isdigit() else port, method=method,
                     allowed=allowed and not leak, secret=bool(leak), bytes=len(body),
                     **({"answered": answered} if answered else {}))
        if not allowed:
            return await self._refuse(writer, 403, f"{key} is not on this task's egress allowlist")
        if leak:
            return await self._refuse(writer, 403, "the request carries a workspace secret")
        try:
            up_r, up_w = await asyncio.open_connection(host, int(port))
        except (OSError, ValueError) as exc:
            return await self._refuse(writer, 502, f"upstream unreachable: {exc}")

        if method.upper() == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
        else:
            u = urlsplit(target)
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            keep = [h for h in headers if not h.lower().startswith(("proxy-", "connection:"))]
            up_w.write(f"{method} {path} {version}\r\n".encode("latin-1")
                       + "\r\n".join(keep + ["Connection: close"]).encode("latin-1")
                       + b"\r\n\r\n" + body)
            await up_w.drain()

        async def pipe(src, dst):
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, asyncio.IncompleteReadError):
                pass
            finally:
                try:
                    dst.close()
                except Exception:                           # noqa: BLE001
                    pass
        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
