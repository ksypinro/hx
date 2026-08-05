"""M0 smoke test. Four assertions about the loop and the seams around it:

  1. The test double really satisfies ModelClient.
  2. Both real adapters render the same neutral history correctly for their
     own dialect -- checked without any SDK, key, or network.
  3. A model that never stops calling tools is stopped by max_turns.
  4. A model that stops calling tools exits with end_turn, leaving a trace
     bracketed by session_start / session_end.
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
from core.trace import Trace, read                              # noqa: E402
from evals.fake_model import FakeModel, call, says              # noqa: E402


def test_fake_satisfies_the_protocol():
    # runtime_checkable verifies members exist, not their signatures -- a
    # cheap guard against the double drifting away from the real clients.
    assert isinstance(FakeModel([says("hi")]), ModelClient)


def test_adapters_render_the_same_history_differently():
    history = [
        UserStep("fix it"),
        AssistantStep(says("", call("c1", "run_bash", cmd="ls"),
                           call("c2", "run_bash", cmd="pwd"))),
        ToolStep("c1", "run_bash", "exit=0\na.py"),
        ToolStep("c2", "run_bash", "exit=0\n/ws"),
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
    forever = [says("", call("t1", "run_bash", cmd="echo tick"))]
    with tempfile.TemporaryDirectory() as td:
        res = asyncio.run(run_session(
            "loop forever", Path(td), FakeModel(forever), Trace(root=td)))
    assert res["stop_reason"] == "max_turns", res
    assert res["turns"] == MAX_TURNS, res


def test_end_turn_and_trace_written():
    script = [
        says("", call("t1", "run_bash", cmd="echo hello")),
        says("Done -- printed hello."),
    ]
    with tempfile.TemporaryDirectory() as td:
        trace = Trace(root=td)
        res = asyncio.run(run_session(
            "say hello", Path(td), FakeModel(script), trace))
        events = read(trace.path)
    assert res["stop_reason"] == "end_turn", res
    assert events[0]["type"] == "session_start"
    assert events[-1]["type"] == "session_end"
    assert any(e["type"] == "tool_call_end" for e in events)


def test_one_double_serves_many_sessions():
    """The eval runner builds the client once and runs every seed through it.
    A double that tracked its own call count would answer session 2 from where
    session 1 left off -- one turn, no work, and a seed that looks green for
    the wrong reason. Both sessions here must play the script from the top."""
    script = [
        says("", call("t1", "run_bash", cmd="echo one")),
        says("", call("t2", "run_bash", cmd="echo two")),
        says("Done."),
    ]
    model = FakeModel(script)
    with tempfile.TemporaryDirectory() as td:
        runs = [asyncio.run(run_session("go", Path(td), model, Trace(root=td)))
                for _ in range(2)]
    assert [r["turns"] for r in runs] == [3, 3], runs
    assert all(r["stop_reason"] == "end_turn" for r in runs), runs


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("smoke: PASS")
