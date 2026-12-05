"""Build the configured ModelClient, wrapped in the harness's ONE retry policy.

Curriculum 1.2's taxonomy has six classes, of which only three are
blind-retryable. This pilot has hit four of them plus two billing classes the
curriculum does not list -- so every row below is grounded in an incident:

    transient      APITimeoutError / APIConnectionError -- M1 lost four
                   dashboard runs to these              -> retry, backoff
    rate_limit     429                                  -> retry, Retry-After
    overloaded     502/503/504/529                      -> retry, backoff
    context_length 400 "context ... length"             -> NO: M5 compacts
    content_filter                                      -> NO: same answer
    malformed      bad tool-call JSON -- handled in the loop since M0 as a
                   repair prompt, never reaches here    -> NO
    billing        402 "can only afford 2272" (M2)      -> NO, and never
                   silently shrink max_tokens: that changes the configuration
                   the snapshot claims to have measured
    auth           401/403 "Key limit exceeded" (M2) -- the error behind the
                   0/0 PASS bug                         -> NO

The SDK clients are built with max_retries=0, so these are the only retries in
the process and every one of them is visible in the trace.
"""
from __future__ import annotations

import asyncio
import random
import time

from . import config
from .protocol import CachePlan, ModelClient, Turn
from .providers import AnthropicMessagesClient, OpenAIChatClient

TRANSIENT, RATE_LIMIT, OVERLOADED = "transient", "rate_limit", "overloaded"
CONTEXT_LENGTH, CONTENT_FILTER = "context_length", "content_filter"
BILLING, AUTH, BAD_REQUEST = "billing", "auth", "bad_request"
RETRYABLE = {TRANSIENT, RATE_LIMIT, OVERLOADED}


class ModelError(Exception):
    """A model call that will not be retried, or ran out of retries."""

    def __init__(self, kind: str, cause: Exception, attempts: list[dict]):
        super().__init__(f"{kind}: {cause}")
        self.kind, self.cause, self.attempts = kind, cause, attempts


class ContextExceeded(ModelError):
    """The prompt no longer fits. M5's compaction is the handler."""


def _body_status(exc: Exception) -> int | None:
    """M14: an error raised from INSIDE a stream has no HTTP status (the
    response was a 200); its code is in the error body the provider sent."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        code = body.get("code") or (body.get("error") or {}).get("code") \
            if isinstance(body.get("error"), dict) else body.get("code")
        try:
            return int(code)
        except (TypeError, ValueError):
            return None
    return None


def classify(exc: Exception) -> str:
    name = type(exc).__name__
    status = getattr(exc, "status_code", None) or _body_status(exc)
    msg = str(exc).lower()
    if name in ("APITimeoutError", "APIConnectionError", "ReadTimeout",
                "ConnectTimeout", "RemoteProtocolError"):
        return TRANSIENT
    if status == 429:
        return RATE_LIMIT
    if status in (502, 503, 504, 529):
        return OVERLOADED
    if status == 402:
        return BILLING
    if status in (401, 403):
        return AUTH                       # "Key limit exceeded" is a 403
    if status == 400 and "context" in msg and ("length" in msg or "window" in msg):
        return CONTEXT_LENGTH
    if "content" in msg and "filter" in msg:
        return CONTENT_FILTER
    return BAD_REQUEST


def retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) or {}
    try:
        v = headers.get("retry-after")
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


class Retrying:
    """Wraps a ModelClient; owns the only retry policy in the process.

    It holds no trace. Retries that ended in success ride back on
    Turn.meta["retries"]; retries that ended in failure ride on
    ModelError.attempts. The loop writes both into the trace, so the record
    exists whether the call recovered or not.
    """

    def __init__(self, inner: ModelClient, *, budget_s: float = 180,
                 max_attempts: int = 5, sleep=asyncio.sleep, rng=random.random):
        self.inner = inner
        self.name = inner.name
        self.max_tokens = getattr(inner, "max_tokens", None)
        self.budget_s, self.max_attempts = budget_s, max_attempts
        self._sleep, self._rng = sleep, rng

    def delay(self, exc: Exception, attempt: int) -> float:
        # Honour Retry-After exactly when the server sends it; otherwise
        # jittered exponential, capped. A retry slow enough to outlive the
        # five-minute cache TTL turns a cheap turn into a full-price one.
        ra = retry_after(exc)
        if ra is not None:
            return ra
        return min(30.0, 2.0 ** attempt) * (0.5 + 0.5 * self._rng())

    async def complete(self, system, history, tools, *,
                       cache: CachePlan | None = None, on_delta=None, on_retry=None) -> Turn:
        """M14: on_delta is passed through (only when given: a client that
        streams nothing never sees it). A retry after part of a reply was
        previewed calls on_retry at once, with how much the screen must throw
        away; the record still gets every attempt on Turn.meta, as before."""
        start = time.monotonic()
        attempts: list[dict] = []
        for attempt in range(1, self.max_attempts + 1):
            shown = 0

            def counted(d):
                nonlocal shown
                shown += len(getattr(d, "text", ""))
                on_delta(d)

            kw = {"cache": cache}
            if on_delta is not None:
                kw["on_delta"] = counted
            try:
                turn = await self.inner.complete(system, history, tools, **kw)
            except Exception as exc:          # noqa: BLE001 -- classified below
                kind = classify(exc)
                spent = time.monotonic() - start
                a = {"attempt": attempt, "kind": kind, "error": str(exc)[:300],
                     "spent_s": round(spent, 1)}
                if shown:
                    a["discarded_chars"] = shown       # M14: what the screen lost
                attempts.append(a)
                if (kind not in RETRYABLE or attempt == self.max_attempts
                        or spent > self.budget_s):
                    cls = ContextExceeded if kind == CONTEXT_LENGTH else ModelError
                    raise cls(kind, exc, attempts) from exc
                wait = self.delay(exc, attempt)
                if on_retry is not None:              # live: the preview is void NOW
                    on_retry({"attempt": attempt + 1, "kind": kind,
                              "delay_s": round(wait, 1), "discarded_chars": shown})
                await self._sleep(wait)
                continue
            if attempts:
                turn.meta["retries"] = attempts
            return turn
        raise AssertionError("unreachable")


class Deferred:
    """M15 (NFR-1). A ModelClient whose provider SDK is imported in a thread
    started at the first chance, off the critical path to the prompt: the
    openai/anthropic imports are 527/481 ms (walkthrough section 05,
    measurement 8). name and max_tokens come from configuration, so the
    session, the banner and the trace need nothing from the SDK; the first
    complete() waits for the real client. The key was checked already, so a
    missing key still fails at start, before anything opens."""

    def __init__(self, name: str, max_tokens: int, factory):
        self.name, self.max_tokens = name, max_tokens
        self._factory, self._client, self._future = factory, None, None

    def start(self) -> None:
        if self._future is None:
            self._future = asyncio.get_running_loop().run_in_executor(None, self._factory)

    async def client(self):
        if self._client is None:
            self.start()
            self._client = await self._future
        return self._client

    async def complete(self, system, history, tools, **kw) -> Turn:
        return await (await self.client()).complete(system, history, tools, **kw)


def build(provider: str | None = None, model: str | None = None,
          max_tokens: int | None = None, *, deferred: bool = False) -> ModelClient:
    provider = (provider or config.PROVIDER).strip().lower()
    if deferred and provider != "script":
        name, mt = model or config.MODEL, max_tokens or config.MAX_TOKENS
        config.require_key(provider)                 # fail at start, not on the first message
        if provider not in ("openrouter", "openai", "anthropic"):
            raise SystemExit(f"Unknown HX_PROVIDER={provider!r}")
        return Deferred(name, mt, lambda: build(provider, name, mt))
    if provider == "script":
        # M12: the test bed's provider -- before the key check and before any
        # SDK import (core/scripted.py). `model` is the script's path.
        from .scripted import ScriptModel
        if not model:
            raise SystemExit("hx: --provider script needs --model <script.json>")
        # M14: behind the one retry policy too, so a scripted mid-stream
        # fault exercises the same reset path a live one does.
        return Retrying(ScriptModel(model))
    max_tokens = max_tokens or config.MAX_TOKENS
    model = model or config.MODEL
    key = config.require_key(provider)

    if provider == "openrouter":
        client = OpenAIChatClient(
            model=model, api_key=key, max_tokens=max_tokens,
            base_url=config.OPENROUTER_BASE_URL,
            headers={"HTTP-Referer": config.APP_URL, "X-Title": config.APP_TITLE},
            explicit_cache=model.startswith("anthropic/"),
            route_provider=config.ROUTE_PROVIDER)
    elif provider == "openai":
        client = OpenAIChatClient(model=model, api_key=key, max_tokens=max_tokens)
    elif provider == "anthropic":
        client = AnthropicMessagesClient(model=model, api_key=key,
                                         max_tokens=max_tokens)
    else:
        raise SystemExit(f"Unknown HX_PROVIDER={provider!r}")
    return Retrying(client)
