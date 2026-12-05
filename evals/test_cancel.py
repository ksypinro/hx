"""M7: cancellation reaches every process and ends every trace. Free.

Found while designing subagents (M7 walkthrough, section 17): cancelling a
sandboxed command raised CancelledError in the caller and left the whole
process tree running -- three survivors of `sleep 30 & sleep 31`. A parent
that gives up on a subagent must not leave the subagent's work behind, and a
cancelled session must still say so in its trace, or its cost vanishes from
every rollup.
"""
import asyncio
import os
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
from core import sandbox as sb                     # noqa: E402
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


# The docker backend leaked differently: killing the `docker run` client left
# the container running on the daemon, and `--rm` never fired. Free, and
# skipped (with a line saying so) where Docker is not running.
def _docker_box(td: str, wall_s: int) -> Sandbox:
    return Sandbox(Path(td), backend="docker", limits=sb.Limits(wall_s=wall_s))


def _mine() -> list[str]:
    return sb.leaked_containers(prefix=f"hx-{os.getpid()}-")


def test_docker_timeout_leaves_no_container():
    if not sb.available("docker"):
        print("  skip docker not running"); return
    with tempfile.TemporaryDirectory() as td:
        r = asyncio.run(_docker_box(td, 3).run("while true; do :; done"))
        assert r.killed, r
        assert _mine() == [], _mine()


def test_docker_cancel_leaves_no_container():
    if not sb.available("docker"):
        print("  skip docker not running"); return
    with tempfile.TemporaryDirectory() as td:
        got = asyncio.run(cancel_after(
            _docker_box(td, 60).run("while true; do :; done"), 3))
        assert got == "cancelled"
        assert _mine() == [], _mine()


def test_a_tool_never_reads_hx_stdin():
    """M15 (walkthrough section 05, measurement 11): a command the agent runs
    must not read hx's own stdin -- the person's keystrokes in the TUI, the
    protocol's lines in stream-json. Both host backends, with data waiting."""
    probe = ("import asyncio, sys, tempfile; from pathlib import Path; "
             f"sys.path.insert(0, {str(ROOT)!r}); from core.sandbox import Sandbox; "
             "ws = Path(tempfile.mkdtemp()); "
             "b = Sandbox(ws, egress=sys.argv[1] or None); "
             "print(repr(asyncio.run(b.run('head -c 40', ws)).output))")
    for eg in ("off", ""):
        p = subprocess.run([sys.executable, "-c", probe, eg], input="typed-by-the-person\n",
                           capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, p.stderr
        assert "typed-by-the-person" not in p.stdout, (eg or "default", p.stdout)


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("cancel: PASS")
