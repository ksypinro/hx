"""M4: the retry taxonomy, against fake errors. Keyless and instant.

Every class here is one this pilot has actually hit or will (G4 exists to hit
context_length). The two billing classes are not in the curriculum's list;
the pilot added them after a 403 produced a gate that reported PASS on a run
where nothing succeeded.
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import model as M                                   # noqa: E402
from core.protocol import Turn                                # noqa: E402


class APITimeoutError(Exception):        # classify() matches on class name
    pass


class Status(Exception):
    def __init__(self, code, msg="", retry_after=None):
        super().__init__(msg or f"status {code}")
        self.status_code = code
        self.response = type("R", (), {"headers": (
            {"retry-after": str(retry_after)} if retry_after is not None else {})})()


class Flaky:
    """Raises the scripted errors in order, then succeeds."""
    name = "flaky"

    def __init__(self, errors):
        self.errors, self.calls = list(errors), 0

    async def complete(self, system, history, tools, *, cache=None):
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return Turn(text="ok")


def run(errors, **kw):
    slept = []

    async def sleep(s):
        slept.append(s)

    inner = Flaky(errors)
    r = M.Retrying(inner, sleep=sleep, rng=lambda: 1.0, **kw)
    try:
        out = asyncio.run(r.complete("s", [], []))
    except M.ModelError as e:
        return e, inner.calls, slept
    return out, inner.calls, slept


def test_classify_table():
    cases = [
        (APITimeoutError("t"), M.TRANSIENT),
        (Status(429), M.RATE_LIMIT),
        (Status(529), M.OVERLOADED),
        (Status(503), M.OVERLOADED),
        (Status(402, "can only afford 2272"), M.BILLING),
        (Status(403, "Key limit exceeded"), M.AUTH),
        (Status(400, "maximum context length exceeded"), M.CONTEXT_LENGTH),
        (Status(400, "blocked by content filter"), M.CONTENT_FILTER),
        (Status(400, "bad field"), M.BAD_REQUEST),
    ]
    for exc, want in cases:
        assert M.classify(exc) == want, (exc, M.classify(exc), want)


def test_transient_is_retried_and_recorded():
    out, calls, slept = run([APITimeoutError("t"), APITimeoutError("t")])
    assert isinstance(out, Turn) and calls == 3
    assert [a["kind"] for a in out.meta["retries"]] == ["transient", "transient"]
    assert slept == [2.0, 4.0]            # 2**attempt with jitter pinned to 1.0


def test_rate_limit_honours_retry_after_exactly():
    out, calls, slept = run([Status(429, retry_after=7)])
    assert isinstance(out, Turn) and slept == [7.0]


def test_billing_and_auth_are_never_retried():
    """M2 hit both. Retrying either wastes time and changes nothing; silently
    shrinking max_tokens to fit would change what the snapshot measured."""
    for err, kind in ((Status(402, "can only afford 2272"), M.BILLING),
                      (Status(403, "Key limit exceeded"), M.AUTH)):
        e, calls, slept = run([err])
        assert isinstance(e, M.ModelError) and e.kind == kind
        assert calls == 1 and slept == []


def test_context_length_raises_for_compaction():
    e, calls, _ = run([Status(400, "maximum context length exceeded")])
    assert isinstance(e, M.ContextExceeded) and calls == 1


def test_attempts_are_capped_and_all_recorded():
    e, calls, slept = run([APITimeoutError("t")] * 10, max_attempts=4)
    assert isinstance(e, M.ModelError) and e.kind == M.TRANSIENT
    assert calls == 4 and len(e.attempts) == 4 and len(slept) == 3


def test_sdk_retries_are_disabled():
    """Two stacked policies, one of them invisible, is how a 120s timeout
    became six minutes."""
    from core.providers import AnthropicMessagesClient, OpenAIChatClient
    oai = OpenAIChatClient(model="m", api_key="offline-test")
    ant = AnthropicMessagesClient(model="m", api_key="offline-test")
    assert oai.client.max_retries == 0, oai.client.max_retries
    assert ant.client.max_retries == 0, ant.client.max_retries


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("retry: PASS")
