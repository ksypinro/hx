"""M16 -- fit per-token prices to reported costs (walkthrough sections 05, 14).
By hand, on the local corpus (not in git); prints what goes into core/models.json.

    python evals/fit_prices.py [--model ~deepseek/deepseek-flash-latest]

cost_usd = a * uncached_input + b * cached_input + c * output, least squares
with no intercept, over every response that REPORTED a cost. Prints the three
prices per million tokens and how well they reproduce each reported cost.
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                                     # noqa: E402
from evals.fit_context import solve                             # noqa: E402


def main() -> None:
    want = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv \
        else "~deepseek/deepseek-flash-latest"
    X, y = [], []
    for f in sorted(glob.glob(str(ROOT / "traces" / "*.jsonl"))):
        with open(f) as fh:
            if json.loads(fh.readline()).get("model") != want:
                continue
        for e in read(f, torn_tail_ok=True).of("model_response"):
            if e.get("cost_usd") is None:
                continue
            i, c, o = e.get("input_tokens") or 0, e.get("cached_tokens") or 0, e.get("output_tokens") or 0
            X.append([i - c, c, o])
            y.append(e["cost_usd"])
    beta = solve(X, y)
    rel = sorted(abs(sum(a * b for a, b in zip(x, beta)) / t - 1) for x, t in zip(X, y) if t > 0)
    tot = sum(sum(a * b for a, b in zip(x, beta)) for x in X) / sum(y) - 1
    print(json.dumps({"model": want, "responses": len(y),
                      "usd_per_M": {"input": round(beta[0] * 1e6, 4), "cached_input": round(beta[1] * 1e6, 4),
                                    "output": round(beta[2] * 1e6, 4)},
                      "within_1pct": round(sum(r <= .01 for r in rel) / len(rel), 4),
                      "within_5pct": round(sum(r <= .05 for r in rel) / len(rel), 4),
                      "total_error": round(tot, 6), "total_usd": round(sum(y), 4)}, indent=1))


if __name__ == "__main__":
    main()
