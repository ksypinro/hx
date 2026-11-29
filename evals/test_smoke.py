"""Smoke test: the loop and the seams around it, with no key and no network.

  1. The test double really satisfies ModelClient.
  2. Both real adapters render the same neutral history correctly for their
     own dialect -- checked without any SDK, key, or network.
  3. A model that never stops calling tools is stopped by max_turns.
  4. A model that stops calling tools exits with end_turn, leaving a trace
     bracketed by session_start / session_end.
  5. One double can drive many sessions (M1: so can one real client).
  6. M1's trace layer: headers, schema rejection, blob dedup, redaction.
  7. M2's tool layer: the linter, read-before-edit and the path that
     satisfies it, staleness, truncation, and the error taxonomy.
"""
import asyncio
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.loop import MAX_TURNS, run_session                    # noqa: E402
from core.protocol import AssistantStep, ModelClient, ToolStep, UserStep  # noqa: E402
from core.providers import AnthropicMessagesClient, OpenAIChatClient      # noqa: E402
from core.tools import SPECS, ToolLayer, lint                  # noqa: E402
from core.trace import SCHEMA, Trace, read                      # noqa: E402
from evals.fake_model import FakeModel, call, says              # noqa: E402


def test_fake_satisfies_the_protocol():
    # runtime_checkable verifies members exist, not their signatures -- a
    # cheap guard against the double drifting away from the real clients.
    assert isinstance(FakeModel([says("hi")]), ModelClient)


def test_adapters_render_the_same_history_differently():
    history = [
        UserStep("fix it"),
        AssistantStep(says("", call("c1", "bash", cmd="ls"),
                           call("c2", "bash", cmd="pwd"))),
        ToolStep("c1", "bash", "exit=0\na.py"),
        ToolStep("c2", "bash", "exit=0\n/ws"),
    ]

    # OpenAI dialect: one `tool` message per result.
    oai = OpenAIChatClient._messages("SYS", history)
    assert [m["role"] for m in oai] == [
        "system", "user", "assistant", "tool", "tool"]
    assert oai[3]["tool_call_id"] == "c1"

    # Anthropic dialect: results merge into ONE user message, system is not
    # a message at all.
    ant = AnthropicMessagesClient._messages(history)
    assert [m["role"] for m in ant] == ["user", "assistant", "user"]
    assert len(ant[2]["content"]) == 2
    assert ant[2]["content"][0]["type"] == "tool_result"


def test_max_turns_stops_a_runaway_loop():
    forever = [says("", call("t1", "bash", cmd="echo tick"))]
    with tempfile.TemporaryDirectory() as td:
        res = asyncio.run(run_session(
            "loop forever", Path(td), FakeModel(forever), Trace(root=td)))
    assert res["stop_reason"] == "max_turns", res
    assert res["turns"] == MAX_TURNS, res


def test_end_turn_and_trace_written():
    script = [
        says("", call("t1", "bash", cmd="echo hello")),
        says("Done -- printed hello."),
    ]
    with tempfile.TemporaryDirectory() as td:
        trace = Trace(root=td, provider="fake", model="fake")
        res = asyncio.run(run_session(
            "say hello", Path(td), FakeModel(script), trace))
        s = read(trace.path)
    assert res["stop_reason"] == "end_turn", res
    assert s.header["schema"] == SCHEMA and s.header["session"] == s.id
    assert s.events[0]["type"] == "session_start"
    # M1 relaxes M0's "session_end is the last line": the eval runner appends
    # a verdict after grading, because a trace that does not contain its own
    # outcome is useless to M10. The invariant is that no SESSION event may
    # follow session_end.
    kinds = [e["type"] for e in s.events]
    assert "session_end" in kinds
    assert set(kinds[kinds.index("session_end") + 1:]) <= {"verdict"}
    assert any(e["type"] == "tool_call_end" for e in s.events)


def test_trace_rejects_a_foreign_schema():
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "old.jsonl"
        p.write_text('{"type":"header","schema":0,"session":"x"}\n')
        try:
            read(p)
        except ValueError as e:
            assert "schema v0" in str(e) and f"v{SCHEMA}" in str(e), e
        else:
            raise AssertionError("a v0 trace was accepted")

        p.write_text('{"seq":1,"type":"session_start"}\n')      # an M0 trace
        try:
            read(p)
        except ValueError as e:
            assert "no header" in str(e), e
        else:
            raise AssertionError("a headerless trace was accepted")


def test_blobs_dedupe_and_secrets_are_redacted():
    big = "x" * 5000
    with tempfile.TemporaryDirectory() as td:
        t = Trace(root=td)
        a = t.emit("tool_call_end", output=big)
        b = t.emit("tool_call_end", output=big)
        assert a["output"]["ref"] == b["output"]["ref"], "identical output, two blobs"
        assert len(list((Path(td) / "blobs").glob("*.txt"))) == 1

        # Shape-based redaction catches a key that was never in our env --
        # one the agent found in the workspace.
        leaked = t.emit("tool_call_end", output="key=sk-or-v1-" + "a" * 40)
        assert "sk-or-v1-" not in leaked["output"], leaked
        # ...including inside nested args, which are scrubbed but never blobbed
        # so that replay can still compare them byte for byte.
        nested = t.emit("tool_call_start", args={"cmd": "echo ghp_" + "b" * 36})
        assert "ghp_" not in nested["args"]["cmd"], nested
        assert isinstance(nested["args"], dict), "args must stay inline"


def test_one_double_serves_many_sessions():
    """The eval runner builds the client once and runs every seed through it.
    A double that tracked its own call count would answer session 2 from where
    session 1 left off -- one turn, no work, and a seed that looks green for
    the wrong reason. Both sessions here must play the script from the top."""
    script = [
        says("", call("t1", "bash", cmd="echo one")),
        says("", call("t2", "bash", cmd="echo two")),
        says("Done."),
    ]
    model = FakeModel(script)
    with tempfile.TemporaryDirectory() as td:
        runs = [asyncio.run(run_session("go", Path(td), model, Trace(root=td)))
                for _ in range(2)]
    assert [r["turns"] for r in runs] == [3, 3], runs
    assert all(r["stop_reason"] == "end_turn" for r in runs), runs


def test_tool_specs_pass_the_linter():
    """specs.py is prompt text, and prompt text decays invisibly because
    nothing breaks when it does. This is the thing that breaks."""
    problems = lint(SPECS)
    assert not problems, "\n".join(problems)
    assert len(SPECS) == 6, [s.name for s in SPECS]


def test_read_before_edit_and_the_path_that_satisfies_it():
    """A precondition that correct behaviour can trip is a trap, not a rule.

    Three claims: an unread file is rejected, reading then editing works, and
    a SECOND edit still works -- because the first one refreshed the stored
    hash rather than invalidating it against itself.
    """
    async def go(ws: Path):
        layer = ToolLayer(ws)
        (ws / "a.py").write_text("x = 1\ny = 2\n")

        blind = await layer.run(call("c", "edit_file", path="a.py",
                                     old_text="x = 1", new_text="x = 9"))
        assert not blind.ok and blind.error_kind == "unread", blind

        await layer.run(call("c", "read_file", path="a.py"))
        first = await layer.run(call("c", "edit_file", path="a.py",
                                     old_text="x = 1", new_text="x = 9"))
        assert first.ok and first.changed, first

        second = await layer.run(call("c", "edit_file", path="a.py",
                                      old_text="y = 2", new_text="y = 8"))
        assert second.ok, f"own edit invalidated the read: {second.output}"
        assert (ws / "a.py").read_text() == "x = 9\ny = 8\n"

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(go(Path(td)))


def test_stale_read_is_rejected():
    """The other half of the invariant: something else changed the file."""
    async def go(ws: Path):
        layer = ToolLayer(ws)
        (ws / "a.py").write_text("x = 1\n")
        await layer.run(call("c", "read_file", path="a.py"))
        (ws / "a.py").write_text("x = 1\nz = 3\n")     # changed behind our back
        r = await layer.run(call("c", "edit_file", path="a.py",
                                 old_text="x = 1", new_text="x = 9"))
        assert not r.ok and r.error_kind == "stale", r

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(go(Path(td)))


def test_read_file_numbers_survive_truncation():
    """Absolute line numbers, and a notice naming the next call. A window
    labelled 1-200 when it is really 200-400 produces confident wrong edits."""
    async def go(ws: Path):
        (ws / "big.py").write_text("\n".join(f"line{i}" for i in range(1, 501)))
        layer = ToolLayer(ws)
        r = await layer.run(call("c", "read_file", path="big.py",
                                 offset=200, limit=50))
        assert r.truncated, r
        assert "   201| line201" in r.output, r.output[:200]
        assert "offset=250" in r.output, "the notice must name the next call"

        past = await layer.run(call("c", "read_file", path="big.py", offset=900))
        assert not past.ok and past.error_kind == "bad_offset", past
        assert "500 lines" in past.output

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(go(Path(td)))


def test_every_enriched_error_names_a_next_action():
    """The discipline from the walkthrough: if the message ends and the model
    still has to invent something, it is not finished. nonzero_exit is the
    deliberate exception -- the command's own stderr already says it better."""
    async def go(ws: Path):
        (ws / "a.py").write_text("x = 1\n")
        (ws / "sub").mkdir()
        layer = ToolLayer(ws)
        cases = [
            call("c", "read_file", path="nope.py"),
            call("c", "read_file", path="sub"),
            call("c", "edit_file", path="a.py", old_text="q", new_text="r"),
            call("c", "grep", pattern="def ("),
            call("c", "grep", pattern="zzzz"),
            call("c", "read_file", path="../../etc/hosts"),
            call("c", "nosuchtool"),
        ]
        for c in cases:
            r = await layer.run(c)
            assert not r.ok, f"{c.name} unexpectedly succeeded"
            assert r.error_kind, c.name
            named = any(t in r.output for t in
                        ("read_file(", "list_dir(", "grep(", "write_file(",
                         "edit_file(", "ignore_case", "replace_all",
                         "available tools"))
            assert named, f"{r.error_kind} names no next action: {r.output}"

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(go(Path(td)))


def test_naive_and_enriched_differ_only_in_text():
    """Both arms of the experiment must agree on the taxonomy, or the
    per-kind breakdown compares different things."""
    async def go(ws: Path):
        (ws / "a.py").write_text("x = 1\n")
        out = {}
        for style in ("naive", "enriched"):
            layer = ToolLayer(ws, errors=style)
            r = await layer.run(call("c", "read_file", path="nope.py"))
            out[style] = r
        assert out["naive"].error_kind == out["enriched"].error_kind
        assert not out["naive"].ok and not out["enriched"].ok
        assert len(out["enriched"].output) > len(out["naive"].output) * 3

    with tempfile.TemporaryDirectory() as td:
        asyncio.run(go(Path(td)))


def test_grep_given_a_file_searches_that_file():
    """Found by M10's first mining round (230 recorded zero-file results):
    grep(path=<a file>) searched nothing and said "No matches"."""
    from core.protocol import ToolCall
    from core.tools import ToolLayer
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        (ws / "billing").mkdir()
        (ws / "billing" / "handlers.py").write_text("def handle_payout_created():\n    pass\n")
        layer = ToolLayer(ws)
        g = lambda **a: asyncio.run(layer.run(ToolCall("g", "grep", a, "{}"), ws))   # noqa: E731
        r = g(pattern="def handle_", path="billing/handlers.py")
        assert r.ok and "billing/handlers.py:1:" in r.output, r.output
        assert g(pattern="def handle_", path="billing/handlers.py", glob="*.py").ok
        r = g(pattern="def handle_", path="billing/handlers.py", glob="*.md")
        assert not r.ok and r.error_kind == "no_match"           # the glob still filters
        assert g(pattern="def handle_", path="billing").ok        # directories unchanged


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("smoke: PASS")
