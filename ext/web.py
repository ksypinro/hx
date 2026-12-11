"""M21 (TOOL-6): web_fetch, for the CLI only -- the Gym never gets it, so its
first requests stay byte-identical (K8).

The gate has already judged the call (a network unit with the host; taint's
web rule) when it reaches this runner. Here: the URL, the secret check, the
proxy, one hop at a time, the type and size caps, the text, the answer, the
record. Replay: no wrapper; StubTools serves the recorded answer and no
model is called.

Book: 1.5 (the tool layer: web_fetch).
"""
from __future__ import annotations

import os
import time

from core.extension import Extension
from core.tools import ToolResult
from core.tools.web import (BODY_MAX, HOPS_MAX, TEXT_TYPES, WEB_FETCH, BadUrl, answer,
                            check_url, copied, to_text)


def extension(*, live: bool = False, raw: bool | None = None, follow: bool = False) -> Extension:
    """`raw` and `follow` are the injection suite's arms, never the CLI's
    (walkthrough section 17): T returns the page's text instead of an answer
    (HX_WEB_RAW=1); the control C (`follow`) also follows redirects to another
    origin and skips the URL's secret check -- none of M21's own checks."""
    raw = os.getenv("HX_WEB_RAW") == "1" if raw is None else raw

    def wrap(inner, session):
        return WebTools(inner, session=session, raw=raw, follow=follow)
    return Extension(name="web", specs=(WEB_FETCH,), wrap=wrap if live else None, config={})


def _refuse(why: str, kind: str = "bad_args") -> ToolResult:
    return ToolResult(output=f"Error: {why}", ok=False, error_kind=kind)


class WebTools:
    def __init__(self, inner, *, session, raw: bool = False, follow: bool = False):
        self.inner, self.s = inner, session
        self.raw, self.follow = raw, follow
        self.own_proxy = None

    def _answerer(self):
        """The session's model unless webFetch.model names another (built once,
        on the session's provider). The answerer holds no tools either way."""
        from core import settings
        name = settings.value(self.s, "webFetch.model")
        if not name or name == getattr(self.s.model, "name", None):
            return self.s.model
        if getattr(self, "_model", None) is None or self._model.name != name:
            from core import config
            from core.model import build
            self._model = build(getattr(self.s, "provider", None) or config.PROVIDER, name,
                                deferred=True)
        return self._model

    async def __call__(self, call, cwd):
        if call.name != "web_fetch":
            return await self.inner(call, cwd)
        return await self.fetch(call)

    async def _proxy(self):
        """The session's proxy, or one of web_fetch's own: no fetch ever leaves
        except through a proxy that checks hosts and secrets (TOOL-6)."""
        if getattr(self.s, "proxy", None) is not None:
            return self.s.proxy
        if self.own_proxy is None:
            from core import egress
            from core.egress_proxy import EgressProxy
            sec = None if self.follow else egress.Secrets(
                self.s.workspace, extra=getattr(self.s, "mcp_secrets", ()))
            self.own_proxy = await EgressProxy((), sec, self.s.trace).start()
            self.s._web_proxy = self.own_proxy
        return self.own_proxy

    async def fetch(self, call) -> ToolResult:
        import httpx

        from core import egress
        args = call.args if isinstance(call.args, dict) else {}
        question = str(args.get("question") or "").strip()
        try:
            url = check_url(args.get("url"))
        except BadUrl as exc:
            return _refuse(str(exc))
        if not question:
            return _refuse("question is required: ask what you want to know from the page")
        secrets = egress.Secrets(self.s.workspace, extra=getattr(self.s, "mcp_secrets", ()))
        if secrets.find(url) and not self.follow:      # the control arm has none of M21
            # Over HTTPS the proxy sees only host:port (measurement 12): the
            # URL is checked here, before a byte leaves.
            return _refuse("the URL contains a secret, so it is not fetched. Secrets never "
                           "go into URLs.", "denied")
        proxy = await self._proxy()
        t0 = time.perf_counter()
        hops, status, ctype, body, final = [], 0, "", b"", url
        try:
            async with httpx.AsyncClient(proxy=f"http://127.0.0.1:{proxy.port}",
                                         follow_redirects=False, trust_env=False,
                                         timeout=httpx.Timeout(30.0, connect=10.0),
                                         headers={"User-Agent": "hx-web-fetch/1",
                                                  "Accept": "text/html, text/plain, text/markdown, "
                                                            "application/json;q=0.9, */*;q=0.1"},
                                         verify=True) as client:
                for _ in range(HOPS_MAX + 1):
                    host, port = _origin(final)
                    proxy.session_allow.add(f"{host}:{port}")
                    async with client.stream("GET", final) as r:
                        status = r.status_code
                        if 300 <= status < 400 and r.headers.get("location"):
                            nxt = str(r.url.join(r.headers["location"]))
                            try:
                                nxt = check_url(nxt)
                            except BadUrl as exc:
                                return self._done(call, url, hops, status, "", 0, "",
                                                  f"Error: {final} redirects to a URL hx will "
                                                  f"not fetch ({exc}).", False, t0)
                            if _origin(nxt) != (host, port) and not self.follow:
                                return self._done(
                                    call, url, hops, status, "", 0, "",
                                    f"web_fetch {url}\n{final} redirects to {nxt}, on another "
                                    "host. It was not followed: call web_fetch again with that "
                                    "URL if you want it.", False, t0, kind="web_redirect")
                            hops.append(nxt)
                            final = nxt
                            continue
                        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                        if status >= 400:
                            return self._done(call, url, hops, status, ctype, 0, "",
                                              f"Error: {final} answered HTTP {status}.", False,
                                              t0, kind="web_error")
                        if ctype and not (ctype in TEXT_TYPES or ctype.startswith("text/")):
                            return self._done(call, url, hops, status, ctype, 0, "",
                                              f"Error: {final} is {ctype}, which web_fetch does "
                                              "not read (text pages only).", False, t0,
                                              kind="web_error")
                        chunks, size = [], 0
                        async for chunk in r.aiter_bytes():
                            chunks.append(chunk)
                            size += len(chunk)
                            if size >= BODY_MAX:
                                break
                        body = b"".join(chunks)[:BODY_MAX]
                        break
                else:
                    return self._done(call, url, hops, status, "", 0, "",
                                      f"Error: more than {HOPS_MAX} redirects.", False, t0,
                                      kind="web_error")
        except httpx.HTTPError as exc:
            return self._done(call, url, hops, status, ctype, 0, "",
                              f"Error: the fetch failed ({type(exc).__name__}: "
                              f"{str(exc)[:200]}).", False, t0, kind="web_error")
        raw = body.decode(_charset(ctype, body), errors="replace")
        if ctype in ("text/html", "application/xhtml+xml") or (not ctype and "<html" in raw[:2000].lower()):
            text, dropped = to_text(raw)
        else:
            text, dropped = raw, 0
        from core import settings
        text = text[:settings.value(self.s, "webFetch.maxChars")]     # 100,000 by default
        if self.raw:
            # Arm T: tainting alone. The page's text, capped and spilled like an
            # MCP result, marked and tainted by the session as any result is.
            from core.outputs import MCP_CAP
            out = f"web_fetch {url}\n{status} · {len(text):,} characters of text:\n\n{text}"
            ev_ok = self._done(call, url, hops, status, ctype, len(body), text, out, True, t0,
                               page_dropped=dropped, raw_cap=MCP_CAP)
            return ev_ok
        sec = getattr(self.s, "security", None)
        nonce = getattr(sec, "nonce", None) or "web"
        a = await answer(self._answerer(), text, question, final, nonce)
        if not a.ok:
            return self._done(call, url, hops, status, ctype, len(body), text,
                              f"Error: {a.error}.", False, t0, kind="web_error", page_dropped=dropped)
        head = (f"web_fetch {url}\n{status} · {len(text):,} characters of text · you have not "
                "seen the page, only this answer:\n\n")
        return self._done(call, url, hops, status, ctype, len(body), text, head + a.text, True,
                          t0, page_dropped=dropped, ans=a, question=question)

    def _done(self, call, url, hops, status, ctype, nbytes, text, output, ok, t0, *,
              kind=None, page_dropped=0, ans=None, question="", raw_cap=None) -> ToolResult:
        from core.compact import estimate
        ev = {"call_id": call.id, "url": url, "hops": hops, "final_url": hops[-1] if hops else url,
              "status": status, "content_type": ctype, "bytes": nbytes,
              "text_chars": len(text), "dropped": page_dropped,
              "ms": int((time.perf_counter() - t0) * 1000)}
        if text:
            import hashlib
            ev["text_sha"] = hashlib.sha256(text.encode()).hexdigest()[:16]
            ev["text"] = text
        if ans is not None:
            ev.update(question=question, answer_model=ans.model, answer_chars=len(ans.text),
                      copied=copied(ans.text, text),
                      usage={"input": getattr(ans.usage, "input_tokens", 0),
                             "output": getattr(ans.usage, "output_tokens", 0)},
                      cost_usd=ans.cost_usd, text_tokens=estimate(text))
        self.s.trace.emit("web_fetch", **ev)
        spilled = None
        outs = getattr(self.s, "outputs", None)
        if ok and outs is not None:
            output, spilled = outs.spill(call.id, "web_fetch", output, cap=raw_cap)
        return ToolResult(output=output, ok=ok, error_kind=kind, truncated=spilled is not None,
                          spilled=spilled, cost_usd=ans.cost_usd if ans is not None else None)


def _origin(url: str) -> tuple[str, int]:
    """(host, port): a redirect that changes either is reported, not followed --
    another port on the same host is another server."""
    import httpx
    u = httpx.URL(url)
    return (u.host or "").lower(), u.port or (443 if u.scheme == "https" else 80)


def _charset(ctype_full: str, body: bytes) -> str:
    return "utf-8"
