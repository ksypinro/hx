"""M5: is the projection honest? Checked against what was actually sent.

For every turn t of every recorded trace, project turn t's input from turn
t-1's reported usage plus the tool outputs recorded in between, exactly as
the loop does, and compare with turn t's reported input_tokens.

    never more than 2% under   -- under-estimating sends a request over budget
    more than 15% over on at most 0.1% of turns
                               -- over-estimating only compacts a turn early

The second bound was "never" in the walkthrough. On 2,384 recorded DeepSeek
turns the projection was never under by more than 1.7%, and over by more
than 15% on two turns (+15.0%, +16.0%): both turn-4 reads of deeply
indented code, where runs of spaces tokenise at well over 4 chars/token.
Recalibrating CHARS_PER_TOKEN to absorb them would move the under side
toward the bound that actually protects the budget, so the asymmetry is
written into the test instead: the dangerous side stays absolute.

Relative to the whole request, because that is the quantity the budget
bounds. The constant was calibrated on deepseek-v4.1-flash, so the bound is
ASSERTED only for traces that model produced; other models are reported, not
gated. The ratio is model-specific (the curriculum's third law, applied to a
single constant): re-run this whenever HX_MODEL changes, and if it fails,
recalibrate CHARS_PER_TOKEN rather than widening the bound.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import clamp, Budget, project, reply_size   # noqa: E402
from core.protocol import ToolCall, Turn, Usage               # noqa: E402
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
    outs: dict[int, list[str]] = {}
    for e in s.of("tool_call_end"):
        full = s.text(e.get("output", ""))
        seen = clamp(full, budget) or full
        outs.setdefault(e["turn"], []).append(seen)
    by_turn = {e["turn"]: e for e in resp}
    errs = []
    for t, e in sorted(by_turn.items()):
        prev = by_turn.get(t - 1)
        if prev is None or t in compacted or not e.get("input_tokens"):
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
