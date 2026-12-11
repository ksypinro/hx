"""M22 -- one warm container per session (spec SBX-3, NFR-2, TOOL-2; walkthrough
M22 section 11; rules D5, D6). Docker-gated: skips, saying so, without Docker.

  same boundary   the warm `docker run` is the per-command one with exactly
                  three differences: --rm out; -d --init in; labels, name,
                  pinned image and `sleep infinity` in place of `bash -lc`
  framing         output and exit codes survive hostile text: a fake END line,
                  quotes, no trailing newline, a command that reads stdin
  semantics (D5)  the working directory carries; the environment does not
  cancel          Esc kills the command inside the container within 500 ms
  the sweep (D6)  a setsid child is gone once the container is idle
  restart         a killed shell is restarted once (sandbox_shell_restarted);
                  twice, and the session uses a container per command
                  (sandbox_fallback) -- never the host
  close           docker rm -f: nothing on the daemon afterwards
  the reaper      a warm container whose hx is gone is removed at the next start
  overhead        SBX-3: under 100 ms per command after warm-up, 20 commands,
                  at the median AND the maximum
  in a session    session_start records warm and the image ID; the container
                  is gone after close

Book: 1.6 section 07 (ephemerality against persistence).
"""
from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core import sandbox as sb  # noqa: E402
from core import warm as W  # noqa: E402


def ws() -> Path:
    d = Path(tempfile.mkdtemp(prefix="hx-warm-"))
    (d / "sub").mkdir()
    return d


async def box_for(d: Path, emit=None, sid=None) -> sb.Sandbox:
    box = sb.Sandbox(d, backend="docker", limits=sb.Limits(wall_s=20))
    box.warm = W.WarmContainer(box, sid or f"t{os.getpid()}{time.monotonic_ns() % 10**6}", emit=emit)
    box.warm.start()
    return box


def in_container(name: str, needle: str) -> int:
    out = subprocess.run(["docker", "top", name, "-eo", "pid,args"], capture_output=True,
                         text=True, timeout=15).stdout
    return sum(1 for ln in out.splitlines()[1:] if needle in ln)


def on_daemon(name: str) -> bool:
    return bool(subprocess.run(["docker", "ps", "-aq", "--filter", f"name=^{name}$"],
                               capture_output=True, text=True, timeout=15).stdout.strip())


def test_the_same_flags_with_three_differences():
    box = sb.Sandbox(ws(), backend="docker")
    cold = box.docker_args("hx-1-x", "/ws")
    hot = W.warm_args(cold, "hx-1-wabc", "sha256:" + "a" * 64, "s1")
    assert cold[:2] == ["run", "--rm"] and hot[:3] == ["run", "-d", "--init"]
    strip_cold = [a for a in cold[2:-3]]
    i = strip_cold.index("--name")
    del strip_cold[i:i + 2]
    body = hot[3:-3]
    labels = ["--name", "hx-1-wabc", "--label", f"{W.WARM_LABEL}=1",
              "--label", f"{W.PID_LABEL}={os.getpid()}", "--label", "hx.session=s1"]
    assert body[:len(labels)] == labels, body[:10]
    assert body[len(labels):] == strip_cold, "the warm container is isolated differently"
    assert hot[-3:] == ["sha256:" + "a" * 64, "sleep", "infinity"]
    for flag in ("--network", "none", "--cap-drop", "ALL", "no-new-privileges", "--pids-limit",
                 "--memory", "--user"):
        assert flag in hot


async def _framing():
    box = await box_for(ws())
    try:
        r = await box.run("echo hi; exit 3")
        assert (r.output, r.exit_code) == ("hi\n", 3), r
        r = await box.run("printf 'END fake 0\\nEND deadbeef 9 0\\nno newline'")
        assert r.output == "END fake 0\nEND deadbeef 9 0\nno newline" and r.exit_code == 0, r
        r = await box.run("""printf '%s\\n' "it's" '"quoted"' '$HOME' '`x`'""")
        assert r.output == "it's\n\"quoted\"\n$HOME\n`x`\n", repr(r.output)
        r = await box.run("cat; echo after")                   # stdin is /dev/null, never the frame
        assert r.output == "after\n", repr(r.output)
        r = await box.run("head -c 300000 /dev/zero | tr '\\0' x; echo")
        assert len(r.output) == 300001, len(r.output)
        r = await box.run("pwd", cwd=box.workspace / "sub")
        assert r.output == "/ws/sub\n", r
        await box.run("export HXV=1; cd /; echo set")
        r = await box.run('echo "[$HXV] $(pwd)"')
        assert r.output == "[] /ws\n", r                       # D5: env and cd do not carry
        r = await box.run("echo $0; shopt -q login_shell && echo login")
        assert "login" in r.output, r                          # bash -lc, as per command
    finally:
        await box.warm.close()


def test_framing_and_semantics():
    asyncio.run(_framing())


async def _cancel_and_sweep():
    box = await box_for(ws())
    try:
        await box.run("true")
        mark = f"sleep {31 + os.getpid() % 1000}.42"
        t = asyncio.create_task(box.run(mark))
        await asyncio.sleep(0.8)
        assert in_container(box.warm.name, mark) == 1
        t0 = time.monotonic()
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
        while in_container(box.warm.name, mark) and time.monotonic() - t0 < 3:
            await asyncio.sleep(0.01)
        ms = (time.monotonic() - t0) * 1000
        assert in_container(box.warm.name, mark) == 0 and ms <= 500, ms        # NFR-2
        r = await box.run("echo alive")
        assert r.output == "alive\n"                           # the shell survived the cancel
        # a timeout: partial output, killed, and the shell still serves
        r = await box.run("echo before; sleep 30", wall_s=1)
        assert r.killed and r.output == "before\n" and "exceeded" in r.reason, r
        # the sweep: setsid, nohup and a double fork are gone once idle
        tag = f"{40 + os.getpid() % 1000}.17"
        r = await box.run(f"setsid sleep {tag} >/dev/null 2>&1 & nohup sleep {tag} >/dev/null 2>&1 & "
                          f"(sleep {tag} &) ; echo started")
        assert r.output == "started\n" and r.swept >= 3, r
        assert in_container(box.warm.name, f"sleep {tag}") == 0
        # ...but never while a sibling's command runs (parallel children)
        sib = asyncio.create_task(box.run(f"sleep 2.{tag.replace('.', '')}"))
        await asyncio.sleep(0.5)
        await box.run(f"setsid sleep {tag} >/dev/null 2>&1 & echo x")
        assert in_container(box.warm.name, f"sleep 2.{tag.replace('.', '')}") == 1, "a sibling was swept"
        r = await sib
        assert r.exit_code == 0, r
        assert in_container(box.warm.name, f"sleep {tag}") == 0    # swept once idle
    finally:
        await box.warm.close()


def test_cancel_inside_and_the_sweep():
    asyncio.run(_cancel_and_sweep())


async def _restart_and_fallback():
    events = []
    box = await box_for(ws(), emit=lambda k, **f: events.append((k, f)))
    try:
        await box.run("true")
        r = await box.run("kill -9 $(head -1 /tmp/hx/shells)")      # the shell itself
        assert r.killed and "restarted" in r.reason, r
        assert [k for k, _ in events] == ["sandbox_shell_restarted"], events
        r = await box.run("echo back")
        assert r.output == "back\n" and box.warm.usable
        r = await box.run("kill -9 $(tail -1 /tmp/hx/shells)")      # twice: give up on warm
        assert not box.warm.usable and events[-1][0] == "sandbox_fallback", events
        r = await box.run("echo per-command; cat /proc/1/cmdline | tr '\\0' ' '")
        assert r.output.startswith("per-command\n") and "sleep infinity" not in r.output, r
        assert box.backend == "docker"                              # never the host
    finally:
        await box.warm.close()


def test_restart_once_then_fall_back_never_to_the_host():
    asyncio.run(_restart_and_fallback())


async def _close_and_reap():
    box = await box_for(ws())
    await box.run("true")
    name = box.warm.name
    assert on_daemon(name)
    await box.warm.close()
    assert not on_daemon(name), "the container outlived close()"
    # an orphan: a warm container labelled with a pid that is gone
    dead = 999_999
    orphan = f"hx-{dead}-wtestreap"
    argv = W.warm_args(sb.Sandbox(ws(), backend="docker").docker_args(), orphan,
                       W.image_id(sb.PINNED_IMAGE), "reap")
    argv = [a if a != f"{W.PID_LABEL}={os.getpid()}" else f"{W.PID_LABEL}={dead}" for a in argv]
    subprocess.run(["docker", *argv], capture_output=True, check=True, timeout=60)
    assert on_daemon(orphan)
    gone = W.reap_orphans()
    assert orphan in gone and not on_daemon(orphan), gone
    assert name not in gone


async def _close_at_once():
    """A session that ends before its first command: close() during the start
    must still leave nothing (the D-Gym found this leak)."""
    names = []
    for _ in range(3):
        box = await box_for(ws())
        names.append(box.warm.name)
        await asyncio.sleep(0.05)
        await box.warm.close()
    left = [n for n in names if on_daemon(n)]
    assert not left, f"close during start leaked {left}"


def test_close_during_start_leaves_nothing():
    asyncio.run(_close_at_once())


def test_close_removes_and_the_reaper_cleans_up():
    asyncio.run(_close_and_reap())


async def _overhead():
    box = await box_for(ws())
    try:
        await box.run("true")
        for _ in range(3):
            await box.run("true")                               # warm-up
        ms = []
        for _ in range(20):
            t = time.perf_counter()
            r = await box.run("true")
            ms.append((time.perf_counter() - t) * 1000)
            assert r.exit_code == 0
        med, mx = statistics.median(ms), max(ms)
        test_overhead_under_100_ms.measured = {"median_ms": round(med, 1), "max_ms": round(mx, 1)}
        assert med < 100 and mx < 100, (med, mx)
    finally:
        await box.warm.close()


def test_overhead_under_100_ms():
    asyncio.run(_overhead())


def test_in_a_real_session():
    """hx -p with --sandbox docker: session_start records warm and the image;
    nothing is left on the daemon after the run."""
    from bed import Bed
    bed = Bed(files={"a.txt": "a\n"}, script=[
        {"calls": [{"name": "bash", "args": {"cmd": "cat a.txt; echo $((6*7))"}}]},
        {"calls": [{"name": "bash", "args": {"cmd": "echo second"}}]},
        {"text": "done"}])
    bed.extra_env["HX_SANDBOX"] = "docker"
    before = set(sb.leaked_containers())
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "bypass",
                "--sandbox", "docker", timeout=120)
    assert r.code == 0 and r.result["result"] == "done", (r.code, r.stderr[-800:])
    start = next(json.loads(ln) for ln in Path(r.result["trace"]).read_text().splitlines()
                 if '"session_start"' in ln)
    eg = start["egress"]
    assert eg["backend"] == "docker" and eg["warm"] is True and eg["image_id"].startswith("sha256:"), eg
    outs = [json.loads(ln) for ln in Path(r.result["trace"]).read_text().splitlines()
            if '"tool_call_end"' in ln]
    assert outs, "no tool calls recorded"
    assert set(sb.leaked_containers()) - before == set(), "a container outlived the session"


def docker_ok() -> bool:
    return sb.available("docker") and W.image_id(sb.PINNED_IMAGE) is not None


if __name__ == "__main__":
    t0 = time.monotonic()
    if not docker_ok():
        print(f"warm: SKIP (Docker or {sb.PINNED_IMAGE} not available; never pulled)")
        raise SystemExit(0)
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}" + (f"  {fn.measured}" if hasattr(fn, "measured") else ""))
    print(f"warm: PASS  ({time.monotonic() - t0:.1f}s)")
