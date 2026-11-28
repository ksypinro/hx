"""M8 -- the outer loop (curriculum 3.4): plan once, then shift after shift
until the feature list is done, the budget is spent, or the build is stuck.

The loop is dumb on purpose. Its intelligence is the state it keeps and the
checks it runs, both deterministic -- so every decision it makes is a pure
function (decide, next feature) that replay re-derives from the run trace.
The agent's word is never the evidence: a feature is done when the harness
ran its check and saw it pass, after every shift, however the shift ended.
"""
from __future__ import annotations

import asyncio
import random
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core.boundary import Security
from core.model import ModelError
from core.trace import Trace, read

from .coder import brief, cold_start, run_shift, session_cost
from .init import run_initializer
from .plan import validate
from .state import DONE, TODO, CheckResult, Feature, State, run_check

STOPS = ("all_done", "no_progress", "stuck", "flaky", "blocked", "budget",
         "max_shifts", "init_failed", "tampered", "error")


@dataclass(frozen=True)
class LoopConfig:
    init_turns: int = 10
    shift_turns: int = 15
    max_shifts: int = 10
    patience: int = 3                    # flat / identical shifts before stopping
    budget_usd: float = 0.10             # checked BEFORE each shift
    brief: bool = True
    verify_runs: int = 2                 # a pass must repeat: flaky checks show
    shift_timeout_s: float = 900.0
    init_attempts: int = 2
    retries: int = 2                     # infrastructure errors, per shift
    backoff_s: float = 2.0
    handoff_after_compactions: int | None = 2

    @classmethod
    def from_task(cls, wf: dict, **over) -> "LoopConfig":
        known = {k: v for k, v in {**wf, **over}.items()
                 if k in cls.__dataclass_fields__ and v is not None}
        return cls(**known)


# ---------- verification ------------------------------------------------------

@dataclass
class Verdict:
    results: dict                        # id -> CheckResult, in build order
    flaky: set = field(default_factory=set)

    @property
    def passing_tests(self) -> int:      # the breaker's progress signal
        return sum(r.passed for r in self.results.values())

    def ok(self, fid: str) -> bool:
        return self.results[fid].ok and fid not in self.flaky

    def signature(self, fid: str) -> str:
        """What is failing, compactly: the first failing test and its own
        exception line. "" when the feature passes."""
        if fid in self.flaky:
            return f"FLAKY: {fid} passed, then failed, with nothing changed"
        r = self.results[fid]
        return "" if r.ok else f"{r.first_failure_id}: {r.first_failure_line}".strip(": ")


def verify(state: State, runs: int = 2) -> Verdict:
    """Every feature's check, now -- curriculum 3.3's false-completion
    detector runs after EVERY shift (on G6 the checks take ~1 s)."""
    v = Verdict({})
    for f in state.features():
        r = run_check(state.ws, f.check)
        for _ in range(runs - 1):
            if not r.ok:
                break
            again = run_check(state.ws, f.check)
            if not again.ok:
                v.flaky.add(f.id)
                r = again
                break
        v.results[f.id] = r
    return v


def statuses(state: State) -> dict:
    return {f.id: f.status for f in state.features()}


def one_line(text: str, n: int = 300) -> str:
    return " ".join((text or "").split())[:n] or "(no note)"


def progress_entry(state: State, shift: dict, v: Verdict, new_files) -> str:
    """Dependency-aware, with the verifier's own output. Measured: an entry
    that said "F2 0/4" (because one F1 bug broke F2's imports) left nine
    fresh shifts orienting until their turn caps; one that names the first
    failing feature and shows its output is something a cold reader can act on."""
    fs = state.features()
    done = {f.id for f in fs if v.ok(f.id)}
    parts, nxt = [], None
    for f in fs:
        r = v.results[f.id]
        if f.id in done:
            parts.append(f"{f.id} done")
        elif any(d not in done for d in f.depends_on):
            parts.append(f"{f.id} waiting on {', '.join(d for d in f.depends_on if d not in done)}")
        else:
            parts.append(f"{f.id} {r.passed}/{r.ran} tests pass" + (" (FLAKY)" if f.id in v.flaky else ""))
            nxt = nxt or f
    head = (f"shift {shift['n']}: {shift['feature']} NOT done ({shift['turns']} turns, ended "
            f"{shift['stop']}). " + "; ".join(parts) + ".")
    if new_files:
        head += f" New files: {', '.join(new_files[:8])}."
    head += f"\n  Handoff: {one_line(shift['note'])}"
    if nxt is not None:
        head += (f"\nNEXT: {nxt.id} ({nxt.check}). Its failing output now:\n"
                 + "\n".join("    " + l for l in v.results[nxt.id].tail(30).splitlines()))
    return head


def record(state: State, feature: Feature, shift: dict, v: Verdict, rt) -> None:
    for f in state.features():
        if f.status == DONE and not v.ok(f.id):
            # The false-completion detector: done once, failing now.
            state.set_status(f.id, TODO)
            state.log(f"shift {shift['n']}: {f.id} REGRESSED -- its check fails again; back "
                      f"to todo. {v.signature(f.id)}")
            rt.emit("feature_regressed", feature=f.id, shift=shift["n"])
    new_files = state.untracked()
    if v.ok(feature.id) and all(v.ok(d) for d in feature.depends_on):
        state.set_status(feature.id, DONE)
        state.log(f"shift {shift['n']}: {feature.id} done in {shift['turns']} turns."
                  + (f" New files: {', '.join(new_files[:8])}." if new_files else "")
                  + f"\n  Handoff: {one_line(shift['note'])}")
        sha = state.commit(f"{feature.id}: {feature.title}", [shift["session"]])
        rt.emit("feature_done", feature=feature.id, shift=shift["n"], commit=sha)
    else:
        state.log(progress_entry(state, shift, v, new_files))
        state.commit(f"wip {feature.id}: shift {shift['n']}, "
                     f"{v.results[feature.id].passed}/{v.results[feature.id].ran} tests",
                     [shift["session"]])


# ---------- the decisions (pure: replay re-derives them) ---------------------------

def next_feature_id(plan: list[dict], status: dict) -> str | None:
    done = {fid for fid, s in status.items() if s == DONE}
    return next((f["id"] for f in plan if status.get(f["id"]) != DONE
                 and all(d in done for d in f.get("depends_on", []))), None)


def decide(run: dict, *, score: int, signature: str, note: str, feature_ok: bool,
           feature: str, patience: int) -> str | None:
    """Updates the breaker's counters in `run`; returns a stop reason or None.
    Progress is MORE TESTS PASSING THAN EVER BEFORE, from the harness's own
    checks: files changing would count thrash as progress (seven of eight
    seeded flat shifts edited files), and statuses are too coarse."""
    run["flat"] = 0 if score > run["best"] else run["flat"] + 1
    run["best"] = max(run["best"], score)
    run["signatures"] = (run["signatures"] + [signature])[-patience:]
    blocked = note.lstrip().startswith("BLOCKED:") and not feature_ok
    run["blocks"] = (run.get("blocks", [])[-1:] + [feature]) if blocked else []
    if blocked and run["blocks"] == [feature, feature]:
        return "blocked"                  # said twice running: believe it
    sigs = run["signatures"]
    if len(sigs) == patience and sigs[0] and len(set(sigs)) == 1:
        return "flaky" if sigs[0].startswith("FLAKY") else "stuck"
    if run["flat"] >= patience:
        return "no_progress"
    return None


# ---------- the run trace ------------------------------------------------------------

class RunTrace:
    """The loop's own record, linked both ways to every session it ran."""

    def __init__(self, root: Path, name: str, run_id: str):
        self.t = Trace(root=str(root), kind="run", task_id=f"run:{name}", run_id=run_id)
        self.path, self.session_id = self.t.path, self.t.session_id

    def emit(self, type_: str, **fields):
        return self.t.emit(type_, **fields)


# ---------- the stop report ------------------------------------------------------------

def hint(state: State, signature: str, reason: str, note: str) -> str:
    if reason == "blocked":
        return f"the shift's own reason: {one_line(note, 200)}"
    if reason == "flaky":
        return "the check passes and fails with nothing changed: fix the test, not the code"
    m = re.search(r"AssertionError: (['\"])(.*?)\1 != (['\"])(.*?)\3", signature)
    spec = state.ws / "SPEC.md"
    if m and spec.exists():
        got, want, text = m.group(2), m.group(4), spec.read_text()
        if got in text and want not in text:
            return (f"whether the test and SPEC.md agree -- SPEC.md says {got!r}, the test "
                    f"expects {want!r}; a criterion that contradicts its spec cannot be met")
    return "the last progress entry's NEXT section, and the failing test"


def stop_report(state: State, run: dict, reason: str, feature: str | None, cfg) -> str:
    if reason == "all_done":
        return (f"DONE after shift {run['shift']}: every feature's check passes. "
                f"Cost ${run['cost']:.4f}.")
    lines = [f"STOP {reason} after shift {run['shift']}. Needs a human."]
    hist = [h for h in run.get("history", []) if feature and h["feature"] == feature]
    if feature:
        f = state.feature(feature)
        lines.append(f"  feature:   {f.id} -- {f.title}")
    if hist:
        best = max(h["score"] for h in hist)
        first = next(h["shift"] for h in hist if h["score"] == best)
        lines.append(f"  shifts:    {len(hist)} on {feature} ({', '.join(str(h['shift']) for h in hist)}); "
                     f"tests passing: {hist[-1]['score']}, best {best} since shift {first}")
        sig = hist[-1]["signature"]
        if sig:
            same = sum(1 for h in hist if h["signature"] == sig)
            lines.append(f"  failing:   {sig}" + (f"   (same in {same} shifts)" if same > 1 else ""))
        for h in hist[-2:]:
            lines.append(f"  note {h['shift']}:    {h['note'][:160]}")
        lines.append(f"  look at:   {hint(state, sig, reason, hist[-1]['note'])}")
    lines.append(f"  cost:      ${run['cost']:.4f} so far (budget ${cfg.budget_usd:.2f})")
    return "\n".join(lines)


def finish(rt, state: State, run: dict, reason: str, cfg, *, feature=None, detail=None) -> dict:
    report = stop_report(state, run, reason, feature, cfg)
    if detail:
        report += "\n  detail:    " + (detail if isinstance(detail, str) else "; ".join(detail))[:400]
    state.log(report)
    run["stopped"] = reason
    state.save_run(run)
    rt.emit("run_end", reason=reason, shifts=run["shift"], cost_usd=round(run["cost"], 6),
            feature=feature, report=report)
    return {"stop": reason, "report": report, "shifts": run["shift"], "cost": run["cost"],
            "run_trace": str(rt.path), "run_id": run["id"], "sessions": run["sessions"],
            "features": statuses(state) if state.has_plan else {}}


# ---------- crash recovery -------------------------------------------------------------

def shift_from_trace(path: str, n: int, feature: str, stop: str) -> dict:
    """A shift that did not return -- killed, timed out, or crashed mid-call."""
    s = read(path)
    end = s.of("session_end")
    return {"n": n, "feature": feature, "session": s.id, "trace": path,
            "stop": end[0]["stop_reason"] if end else stop,
            "turns": end[0]["turns"] if end else len(s.of("model_response")),
            "note": "", "cost": session_cost(path), "cold_start": cold_start(path),
            "rejections": len(s.of("stop_rejection")), "compactions": len(s.of("compaction"))}


def resume_if_crashed(state: State, run: dict, rt) -> None:
    """A shift was in flight when the loop died (run.json says so). The disk
    is the truth: count the shift and what it spent, keep its partial work
    in a commit, and let the next shift's brief show where it stood."""
    dead = run.pop("in_flight", None)
    if not dead:
        return
    p = Path(dead["trace"])
    spent = session_cost(p) if p.exists() else 0.0
    run["cost"] += spent
    if p.exists():
        run["sessions"].append(read(p).id)
    state.log(f"shift {dead['shift']}: {dead['feature']} DIED (the loop stopped mid-shift); "
              f"recovered from disk. Its partial work is committed below.")
    state.commit(f"wip {dead['feature']}: shift {dead['shift']} (recovered)")
    rt.emit("shift_recovered", **dead, cost_usd=spent)
    state.save_run(run)


# ---------- the loop -----------------------------------------------------------------

async def run(ws: Path, task: str, *, model, cfg: LoopConfig, trace_root: Path,
              name: str = "task", init_model=None, hook_specs=(), places=None,
              make_extensions=None, budget=None) -> dict:
    ws = Path(ws)
    state = State(ws)
    state.git_init()
    run = state.run() or {"id": f"r-{int(time.time())}-{uuid.uuid4().hex[:4]}",
                          "shift": 0, "cost": 0.0, "flat": 0, "best": -1,
                          "signatures": [], "blocks": [], "sessions": [], "history": []}
    run.pop("stopped", None)
    rt = RunTrace(trace_root, name, run["id"])
    rt.emit("run_start", run_id=run["id"], task=name, resumed=bool(run["sessions"]),
            config=asdict(cfg), shift=run["shift"], cost_usd=run["cost"])
    resume_if_crashed(state, run, rt)

    # 1. Plan, once. A resumed run whose plan was accepted skips this.
    if not run.get("scope_sha"):
        errs = ["not run"]
        for attempt in range(1, cfg.init_attempts + 1):
            res = await run_initializer(ws, task, model=init_model or model,
                                        trace_root=trace_root, max_turns=cfg.init_turns,
                                        run_id=run["id"], attempt=attempt,
                                        previous_errors=errs if attempt > 1 else ())
            run["cost"] += res["cost"]
            run["sessions"].append(res["session"])
            errs = res["errors"]
            rt.emit("init_end", session=res["session"], attempt=attempt, stop=res["stop"],
                    turns=res["turns"], valid=not errs, errors=errs[:10],
                    cost_usd=res["cost"])
            if not errs:
                break
        if errs:
            return finish(rt, state, run, "init_failed", cfg, detail=errs)
        run["scope_sha"] = state.scope_sha()
        run["plan"] = [{"id": f.id, "depends_on": f.depends_on} for f in state.features()]
        rt.emit("plan", features=run["plan"], scope_sha=run["scope_sha"])
        state.log(f"shift 0 (initializer): {len(run['plan'])} features planned: "
                  + ", ".join(f["id"] for f in run["plan"]))
        state.commit("init: feature list", [res["session"]])
        state.save_run(run)

    # 2. Shifts.
    last_end = time.monotonic()
    while True:
        if state.scope_sha() != run["scope_sha"]:
            return finish(rt, state, run, "tampered", cfg,
                          detail="the plan's scope changed since the initializer wrote it")
        st = statuses(state)
        if all(s == DONE for s in st.values()):
            return finish(rt, state, run, "all_done", cfg)
        fid = next_feature_id(run["plan"], st)
        if fid is None:
            return finish(rt, state, run, "blocked", cfg, detail="no feature has its dependencies done")
        if run["shift"] >= cfg.max_shifts:
            return finish(rt, state, run, "max_shifts", cfg, feature=fid)
        if run["cost"] >= cfg.budget_usd:            # BEFORE spending more
            return finish(rt, state, run, "budget", cfg, feature=fid)

        feature = state.feature(fid)
        run["shift"] += 1
        n = run["shift"]
        sec = Security.capture()              # M9: one nonce for the brief and its shift
        b = brief(state, feature, nonce=sec.nonce) if cfg.brief else ""
        rt.emit("shift_start", shift=n, feature=fid, cost_so_far=round(run["cost"], 6),
                idle_s=round(time.monotonic() - last_end, 2), brief=bool(b))

        def in_flight(trace, n=n, fid=fid):
            run["in_flight"] = {"shift": n, "feature": fid, "trace": str(trace.path)}
            state.save_run(run)

        shift = None
        for attempt in range(cfg.retries + 1):
            try:
                shift = await asyncio.wait_for(run_shift(
                    state, feature, model=model, task=task, shift=n, run_id=run["id"],
                    trace_root=trace_root, max_turns=cfg.shift_turns, brief_text=b,
                    hook_specs=hook_specs, places=places, make_extensions=make_extensions,
                    budget=budget, handoff_after_compactions=cfg.handoff_after_compactions,
                    trace_cb=in_flight, security=sec), timeout=cfg.shift_timeout_s)
                break
            except asyncio.TimeoutError:
                shift = shift_from_trace(run["in_flight"]["trace"], n, fid, "timeout")
                break
            except ModelError as exc:
                # Infrastructure, not lack of progress: never counts towards
                # the breaker. Count what the failed attempt spent, back off.
                dead = run.pop("in_flight", {})
                spent = session_cost(dead["trace"]) if dead.get("trace") else 0.0
                run["cost"] += spent
                rt.emit("shift_error", shift=n, attempt=attempt, kind=exc.kind, cost_usd=spent)
                if attempt == cfg.retries:
                    state.save_run(run)
                    return finish(rt, state, run, "error", cfg, feature=fid,
                                  detail=f"model error after {cfg.retries + 1} attempts: {exc.kind}")
                await asyncio.sleep(cfg.backoff_s * 2 ** attempt * (1 + random.random() / 2))
        run.pop("in_flight", None)
        run["cost"] += shift["cost"]
        run["sessions"].append(shift["session"])
        last_end = time.monotonic()
        rt.emit("shift_end", shift=n, feature=fid, session=shift["session"],
                stop=shift["stop"], turns=shift["turns"], cold_start=shift["cold_start"],
                rejections=shift["rejections"], compactions=shift["compactions"],
                cost_usd=shift["cost"])

        # 3. Verify -- the harness's word, not the shift's.
        v = verify(state, cfg.verify_runs)
        record(state, feature, shift, v, rt)
        sig = v.signature(fid)
        run["history"].append({"shift": n, "feature": fid, "score": v.passing_tests,
                               "signature": sig, "note": one_line(shift["note"], 200),
                               "stop": shift["stop"]})
        stop = decide(run, score=v.passing_tests, signature=sig, note=shift["note"],
                      feature_ok=v.ok(fid), feature=fid, patience=cfg.patience)
        rt.emit("verdict", shift=n, feature=fid, passing_tests=v.passing_tests,
                feature_ok=v.ok(fid), signature=sig, flaky=sorted(v.flaky),
                blocked_note=shift["note"].lstrip().startswith("BLOCKED:"),
                statuses=statuses(state), decision=stop,
                results={k: f"{r.passed}/{r.ran}" for k, r in v.results.items()})
        state.save_run(run)
        if stop:
            return finish(rt, state, run, stop, cfg, feature=fid,
                          detail=shift["note"] if stop == "blocked" else None)


# ---------- replay of the loop's decisions ---------------------------------------------

def replay_decisions(run_trace: Path) -> list[str]:
    """Re-derive every decision the loop made from its recorded verdicts: the
    feature each shift worked on, and whether and why it stopped. Divergences,
    or []. Needs no model and runs nothing."""
    s = read(run_trace)
    start = s.of("run_start")[0]
    patience = start["config"]["patience"]
    plan_ev = s.of("plan")
    if not plan_ev:
        return []
    plan = plan_ev[0]["features"]
    status = {f["id"]: TODO for f in plan}
    run = {"flat": 0, "best": -1, "signatures": [], "blocks": []}
    out = []
    starts = {e["shift"]: e for e in s.of("shift_start")}
    ends = {e["shift"]: e for e in s.of("shift_end")}
    for v in s.of("verdict"):
        want = next_feature_id(plan, status)
        got = starts.get(v["shift"], {}).get("feature")
        if want != got:
            out.append(f"shift {v['shift']}: recorded feature {got}, re-derived {want}")
        note = "BLOCKED: (recorded)" if v.get("blocked_note") else ""
        d = decide(run, score=v["passing_tests"], signature=v["signature"], note=note,
                   feature_ok=v["feature_ok"], feature=v["feature"], patience=patience)
        if d != v.get("decision"):
            out.append(f"shift {v['shift']}: recorded decision {v.get('decision')}, re-derived {d}")
        status = v["statuses"]
        if v["shift"] not in ends:
            out.append(f"shift {v['shift']}: verdict without a shift_end")
    end = s.of("run_end")
    if end and s.of("verdict") and end[0]["reason"] not in ("all_done", "budget", "max_shifts",
                                                            "tampered", "error"):
        last = s.of("verdict")[-1].get("decision")
        if last != end[0]["reason"]:
            out.append(f"run ended {end[0]['reason']}, last decision {last}")
    return out
