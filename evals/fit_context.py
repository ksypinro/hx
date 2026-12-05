"""M16 -- fit /context's per-category factors on the local corpus (walkthrough
sections 05, 11). By hand, not in the free suite: traces/ is not in git.

    python evals/fit_context.py            fit on even sessions, test on odd; print
    python evals/fit_context.py --write    also rewrite FACTORS in core/report.py,
                                           only if the held-out check passes

Every request of every real DeepSeek session is rebuilt through replay exactly
as it was sent (evals/context_corpus.py), estimated by category, and the
provider's input_tokens is regressed on five category sums (least squares, no
intercept). The bar: >= 95% of held-out requests within 5%.
"""
from __future__ import annotations

import glob
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.report import GROUP, categories                      # noqa: E402
from evals.context_corpus import calibrated_model, rebuilt_requests   # noqa: E402

KEYS = ("head", "opening", "messages", "tool_results", "compacted")


def solve(X, y):
    k = len(X[0])
    A = [[sum(r[i] * r[j] for r in X) for j in range(k)] for i in range(k)]
    b = [sum(r[i] * t for r, t in zip(X, y)) for i in range(k)]
    for c in range(k):
        p = max(range(c, k), key=lambda r: abs(A[r][c]))
        A[c], A[p], b[c], b[p] = A[p], A[c], b[p], b[c]
        for r in range(k):
            if r != c and A[c][c]:
                f = A[r][c] / A[c][c]
                A[r] = [a - f * q for a, q in zip(A[r], A[c])]
                b[r] -= f * b[c]
    return [b[i] / A[i][i] if A[i][i] else 1.0 for i in range(k)]


def main() -> None:
    rows = []
    files = [f for f in sorted(glob.glob(str(ROOT / "traces" / "*.jsonl"))) if calibrated_model(f)]
    for i, f in enumerate(files):
        try:
            reqs = rebuilt_requests(f)
        except Exception:                                   # noqa: BLE001
            continue
        for view, tools, n in reqs:
            raw = categories(view, tools)
            x = dict.fromkeys(KEYS, 0)
            for k, v in raw.items():
                x[GROUP[k]] += v
            rows.append(([x[k] for k in KEYS], n, i % 2))
    tr = [r for r in rows if r[2] == 0]
    te = [r for r in rows if r[2] == 1]
    beta = solve([r[0] for r in tr], [r[1] for r in tr])
    err = sorted(abs(sum(a * b for a, b in zip(r[0], beta)) / r[1] - 1) for r in te)
    within = sum(e <= 0.05 for e in err) / len(err)
    out = {"sessions": len(files), "requests": len(rows), "factors": dict(zip(KEYS, [round(b, 3) for b in beta])),
           "held_out_median": round(err[len(err) // 2], 4), "held_out_within_5pct": round(within, 4)}
    print(json.dumps(out, indent=1))
    if "--write" in sys.argv:
        if within < 0.95:
            raise SystemExit("held-out check failed: FACTORS not written")
        p = ROOT / "core" / "report.py"
        s = p.read_text()
        new = "FACTORS = {" + ", ".join(f'"{k}": {v}' for k, v in out["factors"].items()) + "}"
        s = re.sub(r"FACTORS = \{[^}]*\}", new, s, count=1)
        p.write_text(s)
        print("wrote", new)


if __name__ == "__main__":
    main()
