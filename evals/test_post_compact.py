"""Post-compaction regression on paired forks. Costs money: live continuations.

    on_track(T)          := the oracle continuation from T passes
    post_compact_regress := P(compacted continuation fails | on_track(T))

For each recorded G4 session that compacted, take its FIRST compaction, at
turn T, and run two futures from the identical state:

    rebuild     turns 1..T-1 are served from the recording (RecordedModel),
                while every tool call runs FOR REAL -- through the policy
                gate and the sandbox -- on a fresh copy of the workspace, so
                the workspace at T is the one the recording had. Each real
                result is checked against the recorded one; any difference
                that could matter makes the fork INVALID, counted, never
                silently wrong. The loop is handed the RECORDED result, so
                the context at T is byte-identical to the recording's.
    oracle      from T, live, with the budget lifted: nothing is forgotten.
    compacted   from T, live, under the recorded budget. The compaction at T
                is the recorded one -- same cut, same summary, served by
                RecordedSummarizer -- and its block_sha is checked against
                the recording. Later compactions are live.

Pairing is the point. Two independent arms carry all the pre-T variance into
the comparison; two continuations of one rebuilt state differ only in the
compaction plus the model's sampling after T, and repeating the
continuations (--k) averages the sampling.

This is a third mode beside replay and the Gym. Replay never runs tools
(safety, and soundness: output differences could not propagate); forks must
run them, because they need the workspace exactly as it was at T. That is
acceptable now: every call goes through M3's gate and sandbox, the traces
are the harness's own Gym runs, and the output check turns non-determinism
into an invalid fork instead of a wrong one.

The design differs from the walkthrough's sketch in one way: instead of a
resume= seam that restarts the loop from a saved history, the loop runs
from turn 1 with a model that is recorded before T and live from T. That
rebuilds the ledger, the harness facts and the read-before-edit state for
free, by the same code that built them the first time. M8's handoff still
needs resume=; forks no longer do.

    python evals/test_post_compact.py --selftest           # free, FakeModel
    HX_ROUTE_PROVIDER=Wafer python evals/test_post_compact.py --k 2
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config, policy, sandbox, tools                # noqa: E402
from core.compact import Budget, Summarizer                    # noqa: E402
from core.context import Env                                   # noqa: E402
from core.loop import MAX_TURNS, run_session                   # noqa: E402
from core.protocol import turn_index                           # noqa: E402
from core.replay import RecordedModel, RecordedSummarizer      # noqa: E402
from core.trace import Trace, append_event, read, Session      # noqa: E402
from evals.metrics import fork_metrics                         # noqa: E402

TRACES = ROOT / "traces"


class ForkInvalid(Exception):
    """The rebuilt state is not the recorded one."""


class ForkModel:
    """Recorded before turn T, live from turn T. Stateless, like every
    double since M1: the turn is read off the history."""

    def __init__(self, session: Session, live, T: int):
        self.rec, self.live, self.T = RecordedModel(session), live, T
        self.name = live.name

    async def complete(self, system, history, tools_, *, cache=None):
        if turn_index(history) + 1 < self.T:
            return await self.rec.complete(system, history, tools_, cache=cache)
        return await self.live.complete(system, history, tools_, cache=cache)


class ForkSummarizer:
    """The recorded summary at T (same block as the recording), live after."""

    def __init__(self, session: Session, live, T: int):
        self.rec, self.live, self.T = RecordedSummarizer(session), Summarizer(live), T

    async def __call__(self, system, history, tools_, cache, *, keep: int):
        if turn_index(history) + 1 == self.T:
            return await self.rec(system, history, tools_, cache, keep=keep)
        return await self.live(system, history, tools_, cache, keep=keep)


class CheckedTools:
    """Real tools; recorded results handed to the loop for recorded calls.

    Hard mismatch (invalid fork): ok, error_kind, exit_code or changed
    differ, or a non-bash tool's output differs. Soft mismatch (counted,
    tolerated): a bash command with the same status whose output differs
    -- `ls -la` prints mtimes. The loop sees the recorded output either way,
    so the context at T is the recording's.
    """

    def __init__(self, session: Session, real, rec_ws: str, ws: Path):
        self.real, self.rec_ws, self.ws = real, rec_ws, str(ws)
        self.ends = {e["id"]: e for e in session.of("tool_call_end")}
        self.session = session
        self.soft = 0

    def norm(self, text: str, ws: str) -> str:
        return text.replace(ws, "<ws>") if ws else text

    async def __call__(self, call, cwd):
        got = await self.real(call, cwd)
        e = self.ends.get(call.id)
        if e is None:                      # a live call: nothing to check
            return got
        want = self.norm(self.session.text(e.get("output", "")), self.rec_ws)
        for k in ("ok", "error_kind", "exit_code", "changed"):
            if getattr(got, k) != e.get(k, getattr(got, k)):
                raise ForkInvalid(f"turn {e['turn']} {call.name}: {k} "
                                  f"{e.get(k)!r} recorded, {getattr(got, k)!r} rebuilt")
        if self.norm(got.output, self.ws) != want:
            if call.name != "bash":
                raise ForkInvalid(f"turn {e['turn']} {call.name}: output differs")
            self.soft += 1
        return tools.ToolResult(output=self.session.text(e.get("output", "")),
                                ok=e.get("ok", True), error_kind=e.get("error_kind"),
                                exit_code=e.get("exit_code"),
                                truncated=e.get("truncated", False),
                                changed=e.get("changed", False))


def grade(task_dir: Path, ws: Path) -> bool:
    r = subprocess.run(["bash", str(task_dir / "test.sh")], cwd=ws,
                       capture_output=True, text=True, timeout=120,
                       env=sandbox.safe_env(ws))  # as evals/run.py's grade: no harness secrets
    return r.returncode == 0


async def continue_arm(s: Session, task_dir: Path, live, T: int, arm: str,
                       traces: Path) -> dict:
    start = s.of("session_start")[0]
    rec_budget = Budget.from_json(start.get("budget"))
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        shutil.copytree(task_dir / "workspace", ws)
        box = sandbox.Sandbox(ws, backend=config.SANDBOX)
        layer = tools.ToolLayer(ws, sandbox=box)
        trace = Trace(root=str(traces), provider="fork", model=live.name,
                      task_id=task_dir.name)
        checked = CheckedTools(s, policy.PolicyGate(layer.run, box, trace),
                               start["workspace"], ws)
        fork_of = {"session": s.id, "turn": T, "arm": arm}
        if arm == "oracle":
            budget, summ = Budget(tokens=None, enabled=False), None
        else:
            budget, summ = rec_budget, ForkSummarizer(s, live, T)
        try:
            res = await run_session(
                s.text(start["task"]), ws, ForkModel(s, live, T), trace,
                tool_runner=checked, max_turns=start.get("max_turns", MAX_TURNS),
                env=Env.from_json(start.get("env")),
                project_memory=s.text(start.get("memory")) or "",
                budget=budget, summarize=summ, fork_of=fork_of,
                # As recorded, or block_sha at T cannot match.
                anchor=start.get("anchor", 1), facts=start.get("facts", 1),
                compaction=start.get("compaction", 1))
        except ForkInvalid as exc:
            append_event(trace.path, "fork_invalid", reason=str(exc))
            return {"arm": arm, "invalid": str(exc), "trace": trace.path.stem}
        if arm == "compacted":
            got = [e for e in read(trace.path).of("compaction") if e["turn"] == T]
            want = [e for e in s.of("compaction") if e["turn"] == T]
            if not got or got[0]["block_sha"] != want[0]["block_sha"]:
                append_event(trace.path, "fork_invalid", reason="block_sha at T")
                return {"arm": arm, "invalid": "block_sha at T differs",
                        "trace": trace.path.stem}
        passed = grade(task_dir, ws)
        append_event(trace.path, "verdict", task=task_dir.name, passed=passed)
        return {"arm": arm, "passed": passed, "turns": res["turns"],
                "stop": res["stop_reason"], "soft": checked.soft,
                "trace": trace.path.stem}


async def fork_point(path: Path, task_dir: Path, live, k: int, traces: Path,
                     sem: asyncio.Semaphore) -> dict:
    s = read(path)
    T = s.of("compaction")[0]["turn"]

    async def one(arm):
        async with sem:
            try:
                return await continue_arm(s, task_dir, live, T, arm, traces)
            except Exception as exc:                       # noqa: BLE001
                # An infrastructure failure on one continuation is not a
                # verdict on the fork, and must not discard the others --
                # the first live run lost six continuations to one 402.
                return {"arm": arm, "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    runs = await asyncio.gather(*[one(a) for _ in range(k)
                                  for a in ("oracle", "compacted")])
    return {"session": s.id, "turn": T, "runs": runs}


def candidates(task: str) -> list[Path]:
    """Every arm-B session of `task` that compacted and was not itself a fork."""
    out = []
    for p in sorted(TRACES.glob("*.jsonl")):
        try:
            s = read(p)
        except ValueError:
            continue
        st = (s.of("session_start") or [{}])[0]
        if (s.header.get("task_id") == task and not st.get("fork_of")
                and (st.get("budget") or {}).get("enabled")
                and s.of("compaction") and s.of("verdict")):
            out.append(p)
    return out


def report(points: list[dict]) -> dict:
    sessions = [read(TRACES / f"{r['trace']}.jsonl")
                for p in points for r in p["runs"] if "trace" in r]
    m = fork_metrics(sessions)
    invalid = sum(1 for p in points for r in p["runs"] if "invalid" in r)
    m["invalid_runs"] = invalid
    m["errored_runs"] = sum(1 for p in points for r in p["runs"] if "error" in r)
    print(f"\nfork points {m['fork_points']} · pairs on track {m['on_track']} · "
          f"regressions {m['regressions']} · invalid runs {invalid}")
    for p in points:
        cells = " ".join(
            f"{r['arm'][0]}:" + ("INV" if "invalid" in r else "ERR" if "error" in r
                                 else "P" if r["passed"] else "F")
            for r in p["runs"])
        print(f"  {p['session']}  T={p['turn']:<3} {cells}")
    if m["on_track"]:
        print(f"post_compact_regress = {m['regressions']}/{m['on_track']} "
              f"= {m['post_compact_regress']:.0%}   (95% Wilson upper bound "
              f"{m['wilson_upper_95']:.1%})")
        if m["wilson_upper_95"] > 0.10:
            print("n is too small to establish < 10%: the bound is above it.")
    return m


# ---------- the free self-test ---------------------------------------------

def selftest() -> None:
    """The fork machinery, end to end, with no key: a SizedFake recording
    made with REAL tools on a temp workspace, then both arms rebuilt."""
    from evals.fake_model import SizedFake, call, says
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        task_dir = td / "task"
        (task_dir / "workspace").mkdir(parents=True)
        (task_dir / "workspace" / "big.txt").write_text(
            "\n".join(f"line {i} " + "pad " * 20 for i in range(1, 1600)))
        (task_dir / "test.sh").write_text("test -f big.txt\n")
        script = [says("", call(f"r{i}", "read_file", path="big.txt", offset=i * 200))
                  for i in range(8)] + [says("Done.")]
        model = SizedFake(script)
        ws = td / "ws"
        shutil.copytree(task_dir / "workspace", ws)
        traces = td / "traces"
        tr = Trace(root=traces, provider="fake", model=model.name, task_id="t")
        asyncio.run(run_session("read big.txt", ws, model, tr,
                                budget=Budget(tokens=12_000), max_turns=20))
        append_event(tr.path, "verdict", task="t", passed=True)
        s = read(tr.path)
        assert s.of("compaction"), "the recording never compacted"
        pt = asyncio.run(fork_point(tr.path, task_dir, model, 1, traces,
                                    asyncio.Semaphore(2)))
        for r in pt["runs"]:
            assert "invalid" not in r, r
            assert r["passed"] and r["stop"] == "end_turn", r
        forks = [read(traces / f"{r['trace']}.jsonl") for r in pt["runs"]]
        starts = [f.of("session_start")[0]["fork_of"] for f in forks]
        assert {x["arm"] for x in starts} == {"oracle", "compacted"}
        assert not forks[0].of("compaction") and forks[1].of("compaction")
        m = fork_metrics(forks)
        assert m["on_track"] == 1 and m["regressions"] == 0, m
        # A sabotaged workspace makes the fork invalid, never silently wrong.
        (task_dir / "workspace" / "big.txt").write_text("different\n" * 1600)
        pt = asyncio.run(fork_point(tr.path, task_dir, model, 1, traces,
                                    asyncio.Semaphore(2)))
        assert all("invalid" in r for r in pt["runs"]), pt
    print("forks selftest: PASS")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--task", default="g4_long_file")
    ap.add_argument("--k", type=int, default=2, help="continuations per arm per fork point")
    ap.add_argument("--sessions", nargs="*", help="session ids (default: every candidate)")
    # Each in-flight call reserves its maximum cost against the OpenRouter
    # balance (max_tokens is 16,384), so high concurrency on a small balance
    # fails with 402 in_flight_budget_exhausted before the balance is spent.
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--out", default="M5-forks")
    args = ap.parse_args()
    if args.selftest:
        selftest()
        return
    from core.model import build
    live = build(config.PROVIDER, config.MODEL)
    paths = ([TRACES / f"{x}.jsonl" for x in args.sessions] if args.sessions
             else candidates(args.task))
    if not paths:
        raise SystemExit(f"no compacted {args.task} sessions in traces/")
    print(f"{len(paths)} fork points × {args.k} pairs on {live.name} "
          f"(route {config.ROUTE_PROVIDER or 'unpinned'})")
    task_dir = ROOT / "gym" / args.task
    sem = asyncio.Semaphore(args.concurrency)

    async def go():
        return await asyncio.gather(*[fork_point(p, task_dir, live, args.k, TRACES, sem)
                                      for p in paths])
    points = asyncio.run(go())
    m = report(points)
    out = {"metrics": m, "points": points, "model": live.name,
           "route_provider": config.ROUTE_PROVIDER or None, "k": args.k}
    (ROOT / "evals" / "snapshots" / f"{args.out}.json").write_text(
        json.dumps(out, indent=2, default=str))
    print(f"snapshot -> evals/snapshots/{args.out}.json")


if __name__ == "__main__":
    main()
