"""M7: cancellation reaches every process and ends every trace. Free.

Found while designing subagents (M7 walkthrough, section 17): cancelling a
sandboxed command raised CancelledError in the caller and left the whole
process tree running -- three survivors of `sleep 30 & sleep 31`. A parent
that gives up on a subagent must not leave the subagent's work behind, and a
cancelled session must still say so in its trace, or its cost vanishes from
every rollup.
"""
import asyncio
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import Budget                    # noqa: E402
from core.context import Env                       # noqa: E402
from core.loop import run_session                  # noqa: E402
from core.protocol import Turn, Usage              # noqa: E402
from core.sandbox import Sandbox                   # noqa: E402
from core.trace import Trace, read                 # noqa: E402
from evals.fake_model import call, says            # noqa: E402
from ext.hooks import run_process                  # noqa: E402

ENV = Env(date="2026-11-27", platform="darwin", sandbox="host")


def survivors(tag: str) -> list[str]:
    out = subprocess.run(["pgrep", "-f", tag], capture_output=True, text=True).stdout
    return [p for p in out.split() if p]


def cleanup(tag: str) -> None:
    subprocess.run(["pkill", "-f", tag], capture_output=True)


async def cancel_after(coro, seconds: float):
    t = asyncio.create_task(coro)
    await asyncio.sleep(seconds)
    t.cancel()
    try:
        await asyncio.wait_for(t, 3)
    except asyncio.CancelledError:
        return "cancelled"
    return "finished"


def test_cancelled_sandbox_command_leaves_no_survivors():
    tag = "sleep 30.71"                       # unique, so pgrep finds only ours
    with tempfile.TemporaryDirectory() as td:
        try:
            got = asyncio.run(cancel_after(
                Sandbox(Path(td)).run(f"{tag} & {tag}1; echo done"), 0.5))
            time.sleep(0.2)
            assert got == "cancelled"
            assert survivors(tag) == [], survivors(tag)
        finally:
            cleanup(tag)


def test_cancelled_hook_process_leaves_no_survivors():
    tag = "sleep 30.72"
    with tempfile.TemporaryDirectory() as td:
        try:
            got = asyncio.run(cancel_after(
                run_process(["bash", "-c", f"{tag} & {tag}1"], None, Path(td), 60), 0.5))
            time.sleep(0.2)
            assert got == "cancelled"
            assert survivors(tag) == [], survivors(tag)
        finally:
            cleanup(tag)


class SlowModel:
    """Answers turn 1 with a tool call, then parks inside turn 2's call."""
    name = "fake/slow"

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        if len(history) == 1:
            return says("", call("c1", "list_dir", path="."))
        await asyncio.sleep(30)
        return Turn(text="never", tool_calls=(), finish_reason="stop",
                    usage=Usage(1, 1))


def test_cancelled_session_still_ends_its_trace():
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        ws.mkdir()
        trace = Trace(root=Path(td) / "traces", provider="fake", model="fake/slow")
        got = asyncio.run(cancel_after(run_session(
            "t", ws, SlowModel(), trace, env=ENV, project_memory="",
            budget=Budget(tokens=None)), 0.5))
        assert got == "cancelled"
        end = read(trace.path).of("session_end")
        assert len(end) == 1 and end[0]["stop_reason"] == "cancelled", end
        assert end[0]["turns"] == 2


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("cancel: PASS")
