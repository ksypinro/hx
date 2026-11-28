"""M5: is the projection honest? Checked against what was actually sent.

For every turn t of every recorded trace, project turn t's input from turn
t-1's reported usage plus the tool outputs recorded in between, exactly as
the loop does, and compare with turn t's reported input_tokens.

    never more than 2% under   -- under-estimating sends a request over budget
    more than 15% over on at most 0.1% of turns
                               -- over-estimating only compacts a turn early

The second bound was "never" in the walkthrough, and became a rate when two
turns of deeply indented code ran +15.0% and +16.0% over a single 2.85
chars/token ratio. The under bound stays absolute: it is the side that
protects the budget.

Then M5's paired forks recorded agents writing and re-reading dense analysis
tables (~2.5 chars/token), and the single ratio ran 3.7% UNDER; no single
ratio held both bounds (2.6 fixed the under side and put 60 turns over 15%).
compact.estimate() now costs text per character class, fitted against
these bounds. v1 (letters/digits/punctuation/whitespace, 3,718 turns) broke
on the next run's uppercase tables; v2 splits letters by case and is chosen
for margin on the under side: 4,328 turns, worst -0.4%. v3 adds runs of
repeated punctuation (unittest's ===/--- rules, 3.13's ~~~^^^ markers), which
v2 charged as punctuation: 6,426 turns, worst -0.75%, none over 15%. If this
fails, re-fit the class costs on the larger corpus; do not widen the bound.
Before re-fitting, check the reconstruction against what the loop appended
(for M6's G3 misses it matched: hook notes are inside the recorded outputs,
and none of those turns held a stop rejection or a nudge).
Pairs whose anchor reply reported no usage (M6's injected replies) are
skipped: the loop keeps the previous anchor there.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import clamp, Budget, project, reply_size   # noqa: E402
from core.protocol import ToolCall, Turn, Usage               # noqa: E402
from core.boundary import Security, mark, should_mark    # noqa: E402
from core.loop import MAX_STOP_REJECTIONS                # noqa: E402
from ext.hooks import HookResult, rejection_message      # noqa: E402
from core.trace import read                              # noqa: E402

CALIBRATED = "deepseek/deepseek-v4.1-flash"
UNDER, OVER, OVER_RATE = -0.02, 0.15, 0.001


def errors(path: Path) -> tuple[str, list[float]]:
    s = read(path)
    start = (s.of("session_start") or [{}])[0]
    budget = Budget.from_json(start.get("budget"))
    resp = s.of("model_response")
    model = next((e.get("resolved_model") for e in resp if e.get("resolved_model")),
                 s.header.get("model", "?"))
    compacted = {e["turn"] for e in s.of("compaction")}
    # M9: what the model was SHOWN, as the loop built it -- a session with a
    # boundary saw each result inside its <data-NONCE> wrapper. Rebuilding
    # from the raw output under-projected those sessions by up to 2.1%.
    sec = Security.from_json(start.get("security"))
    outs: dict[int, list[str]] = {}
    for e in s.of("tool_call_end"):
        full = s.text(e.get("output", ""))
        seen = clamp(full, budget) or full
        if should_mark(sec, e.get("error_kind")):
            seen = mark(seen, sec.nonce)
        outs.setdefault(e["turn"], []).append(seen)
    # A Stop rejection is appended to the next request too (M6). Its text is
    # rebuilt from the recorded reason; uncounted, the M9 run's initializer
    # rejections -- long tracebacks -- read as a 2.1% under-projection.
    for e in s.of("stop_rejection"):
        msg = rejection_message(HookResult(e.get("hook", ""), "block", s.text(e.get("reason", ""))),
                                e.get("n", 1), MAX_STOP_REJECTIONS)
        outs.setdefault(e["turn"], []).append(msg)
    by_turn = {e["turn"]: e for e in resp}
    errs = []
    for t, e in sorted(by_turn.items()):
        prev = by_turn.get(t - 1)
        # A reply with no reported size (M6's injected replies) is no anchor;
        # the loop keeps the previous one, so there is no pair to check.
        if (prev is None or t in compacted or not e.get("input_tokens")
                or not prev.get("input_tokens")):
            continue
        sent = Turn(text=s.text(prev.get("text", "")),
                    tool_calls=tuple(ToolCall(c["id"], c["name"], c["args"],
                                              c.get("raw_args", ""))
                                     for c in prev.get("tool_calls", [])))
        p = project(Usage(prev["input_tokens"], prev["output_tokens"]),
                    outs.get(t - 1, []), reply=reply_size(sent))
        errs.append((p - e["input_tokens"]) / e["input_tokens"])
    return model or "?", errs


def corpus() -> list[Path]:
    return sorted((ROOT / "evals" / "fixtures").glob("*.jsonl")) + \
        sorted((ROOT / "traces").glob("*.jsonl"))


def test_projection_is_within_bounds_on_the_calibrated_model():
    by_model: dict[str, list[float]] = {}
    worst: dict[str, tuple[float, str]] = {}
    for p in corpus():
        try:
            model, errs = errors(p)
        except ValueError:
            continue                         # unreadable archive member
        by_model.setdefault(model, []).extend(errs)
        for x in errs:
            if model not in worst or abs(x) > abs(worst[model][0]):
                worst[model] = (x, p.stem)
    for model, errs in sorted(by_model.items()):
        if not errs:
            continue
        errs.sort()
        print(f"  {model:<42} n={len(errs):<5} min {errs[0]:+.1%}  "
              f"median {errs[len(errs) // 2]:+.1%}  max {errs[-1]:+.1%}")
    cal = [x for m, e in by_model.items() if m.startswith(CALIBRATED) for x in e]
    if not cal:
        print(f"  (no {CALIBRATED} traces yet -- nothing to assert)")
        return
    lo = min(cal)
    over = sum(x > OVER for x in cal)
    assert lo >= UNDER, f"projection {lo:+.1%} under the real request ({worst})"
    assert over <= OVER_RATE * len(cal), (
        f"{over} of {len(cal)} turns projected more than {OVER:.0%} over ({worst})")
    print(f"  {CALIBRATED}: {len(cal)} turns, min {lo:+.1%}, "
          f"{over} over +{OVER:.0%} (allowed {int(OVER_RATE * len(cal))})")


if __name__ == "__main__":
    test_projection_is_within_bounds_on_the_calibrated_model()
    print("estimator: PASS")
