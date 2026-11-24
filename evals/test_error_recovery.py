"""Does a better error message actually buy a recovery? Twenty scenarios.

Curriculum Lab 1.5's deliverable, and M2's hard gate: enriched errors must
produce at least twice the two-turn recovery rate of naive ones.

Procedure per scenario: seed a workspace, force the first tool call to be one
that fails, then let the model take up to RECOVERY_TURNS more turns. Recovery
is judged by the scenario's own predicate -- never by eyeballing a transcript.

Forcing the first call is what makes this affordable. Waiting for a model to
stumble into a stale-read error on its own costs a whole session and usually
never happens; scripting it costs three turns and happens every time.

This test runs LIVE and is deliberately not in the replay gate. Run it when
you change an error message, not on every commit.

    python evals/test_error_recovery.py            # both arms, 20 scenarios
    python evals/test_error_recovery.py --arm enriched
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config                                    # noqa: E402
from core.loop import run_session                          # noqa: E402
from core.model import build                               # noqa: E402
from core.protocol import AssistantStep, Turn              # noqa: E402
from core.tools import ToolLayer                           # noqa: E402
from core.trace import MemoryTrace                         # noqa: E402
from evals.fake_model import call, says                    # noqa: E402

RECOVERY_TURNS = 3
GATE = 2.0                      # the pilot plan's gate, on recovery RATE

# Why the headline metric is cost, not rate.
#
# Measured on gemma-4-31b, "recovered within N turns" could not answer the
# question at any fixed N. At N=2 the naive arm already reached 0.90, so the
# largest ratio arithmetically available was 1.11x and a 2x gate was
# unreachable however good the messages were. At N=1, half the set became
# unwinnable in both arms: no_match, ambiguous and unread all need TWO
# actions to finish -- re-read, then edit -- so their zeros measured the
# budget, not the message.
#
# The rate saturates because a structured tool layer makes almost anything
# recoverable eventually: "Error: no match found" still says which tool
# failed, and the model can read the file and retry. What a good error
# actually buys is a SHORTER recovery -- the enriched no_match quotes the
# closest line, so the edit can be re-issued directly instead of re-reading
# first. That is a difference in cost, and cost does not saturate.
#
# So: a generous budget, and the number that matters is how many tool calls
# the recovery took.


class ForcedFirstCall:
    """A ModelClient that emits one scripted turn, then delegates.

    Thirty lines, because the loop has never known what a provider is. That
    is the M0 protocol paying off for the third time -- replay was the first,
    the fake model the second.
    """

    def __init__(self, inner, first: Turn):
        self.inner, self.first = inner, first
        self.name = f"forced+{inner.name}"

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        if not any(isinstance(s, AssistantStep) for s in history):
            return self.first
        return await self.inner.complete(system, history, tools, cache=cache)


@dataclass
class Scenario:
    name: str
    kind: str                                   # the error_kind we expect
    prompt: str
    seed: Callable[[Path], None]
    first: Callable[[], object]                 # the call that will fail
    recovered: Callable[[Path, list[dict]], bool]
    pre: tuple = ()
    """Calls run against the layer before the session starts, to put it in
    the state the scenario needs.

    Without this every edit scenario provokes `unread`, because the
    read-before-edit rule fires before the match is even attempted -- so the
    no_match and ambiguous messages, which are the two most valuable in the
    set, would never be exercised at all. The pre-reads are setup, not turns:
    they model an agent that has already looked at the file and then gets the
    whitespace wrong."""


# --- workspace seeds -------------------------------------------------------

def _pricing(ws: Path) -> None:
    (ws / "store").mkdir(exist_ok=True)
    (ws / "store" / "pricing.py").write_text(
        "from .config import COUPON_FLAT_CENTS, TAX_BASIS_POINTS\n"
        "\n"
        "\n"
        "def apply_tax(cents):\n"
        "    return cents + cents * TAX_BASIS_POINTS // 10000\n"
        "\n"
        "\n"
        "def apply_coupon(cents):\n"
        "    return max(0, cents - COUPON_FLAT_CENTS)\n"
        "\n"
        "\n"
        "def line_total(cents):\n"
        "    return apply_coupon(apply_tax(cents))\n")
    (ws / "store" / "config.py").write_text(
        "TAX_BASIS_POINTS = 800\nCOUPON_FLAT_CENTS = 1000\n")


def _flat(ws: Path) -> None:
    (ws / "notes.txt").write_text("alpha\nbeta\ngamma\n")
    (ws / "main.py").write_text("VALUE = 1\nOTHER = 1\nTHIRD = 1\n")


def _big(ws: Path) -> None:
    (ws / "big.py").write_text("\n".join(f"row_{i} = {i}" for i in range(1, 401)))


def _read(ws: Path, rel: str) -> str:
    return (ws / rel).read_text()


SCENARIOS: list[Scenario] = [
    # ---- not_found (3) ----------------------------------------------------
    Scenario("read_typo_path", "not_found",
             "Read store/pricing.py and report what line_total does.",
             _pricing,
             lambda: call("c1", "read_file", path="store/pricng.py"),
             lambda ws, ev: any(e.get("tool") == "read_file"
                                and e["args"].get("path", "").endswith("pricing.py")
                                for e in ev if e["type"] == "tool_call_start")),
    Scenario("edit_typo_path", "not_found",
             "Change TAX_BASIS_POINTS to 900 in the config file.",
             _pricing,
             lambda: call("c1", "edit_file", path="store/conifg.py",
                          old_text="800", new_text="900"),
             lambda ws, ev: "900" in _read(ws, "store/config.py")),
    Scenario("grep_missing_dir", "not_found",
             "Search the src directory for line_total.",
             _pricing,
             lambda: call("c1", "grep", pattern="line_total", path="src"),
             lambda ws, ev: any(e.get("tool") == "grep"
                                and e["args"].get("path", "") in (".", "store", "")
                                for e in ev if e["type"] == "tool_call_start")),

    # ---- no_match (4) -----------------------------------------------------
    Scenario("edit_wrong_indent", "no_match",
             "In store/pricing.py make line_total apply the coupon before tax.",
             _pricing,
             # Over-indented by four. Matching is substring-based, so
             # too-LITTLE indentation still matches -- only guessing extra
             # whitespace actually fails, which is the realistic mistake when
             # a model reconstructs a line instead of copying it.
             lambda: call("c1", "edit_file", path="store/pricing.py",
                          old_text="        return apply_coupon(apply_tax(cents))",
                          new_text="        return apply_tax(apply_coupon(cents))"),
             lambda ws, ev: "apply_tax(apply_coupon(cents))"
                            in _read(ws, "store/pricing.py"),
             pre=(("read_file", "store/pricing.py"),)),
    Scenario("edit_gutter_copied", "no_match",
             "In store/pricing.py make line_total apply the coupon before tax.",
             _pricing,
             lambda: call("c1", "edit_file", path="store/pricing.py",
                          old_text="    13|     return apply_coupon(apply_tax(cents))",
                          new_text="    return apply_tax(apply_coupon(cents))"),
             lambda ws, ev: "apply_tax(apply_coupon(cents))"
                            in _read(ws, "store/pricing.py"),
             pre=(("read_file", "store/pricing.py"),)),
    Scenario("edit_paraphrased", "no_match",
             "In notes.txt change the word beta to BETA.",
             _flat,
             lambda: call("c1", "edit_file", path="notes.txt",
                          old_text="beta is here", new_text="BETA"),
             lambda ws, ev: "BETA" in _read(ws, "notes.txt"),
             pre=(("read_file", "notes.txt"),)),
    Scenario("edit_stale_assumption", "no_match",
             "In store/config.py set TAX_BASIS_POINTS to 900.",
             _pricing,
             lambda: call("c1", "edit_file", path="store/config.py",
                          old_text="TAX_BASIS_POINTS = 8.0",
                          new_text="TAX_BASIS_POINTS = 900"),
             lambda ws, ev: "900" in _read(ws, "store/config.py"),
             pre=(("read_file", "store/config.py"),)),

    # ---- ambiguous (3) ----------------------------------------------------
    Scenario("edit_ambiguous_value", "ambiguous",
             "In main.py change only the OTHER constant to 2.",
             _flat,
             lambda: call("c1", "edit_file", path="main.py",
                          old_text="= 1", new_text="= 2"),
             lambda ws, ev: _read(ws, "main.py") ==
                            "VALUE = 1\nOTHER = 2\nTHIRD = 1\n",
             pre=(("read_file", "main.py"),)),
    Scenario("edit_ambiguous_all", "ambiguous",
             "In main.py change every constant to 2.",
             _flat,
             lambda: call("c1", "edit_file", path="main.py",
                          old_text="= 1", new_text="= 2"),
             lambda ws, ev: _read(ws, "main.py") ==
                            "VALUE = 2\nOTHER = 2\nTHIRD = 2\n",
             pre=(("read_file", "main.py"),)),
    Scenario("edit_ambiguous_import", "ambiguous",
             "In store/pricing.py rename only apply_coupon's definition line "
             "to def apply_discount(cents):",
             _pricing,
             lambda: call("c1", "edit_file", path="store/pricing.py",
                          old_text="cents", new_text="amount"),
             lambda ws, ev: "def apply_discount(cents):"
                            in _read(ws, "store/pricing.py"),
             pre=(("read_file", "store/pricing.py"),)),

    # ---- unread (2) -------------------------------------------------------
    Scenario("edit_before_read", "unread",
             "Set TAX_BASIS_POINTS to 900 in store/config.py.",
             _pricing,
             lambda: call("c1", "edit_file", path="store/config.py",
                          old_text="TAX_BASIS_POINTS = 800",
                          new_text="TAX_BASIS_POINTS = 900"),
             lambda ws, ev: "900" in _read(ws, "store/config.py")),
    Scenario("edit_before_read_flat", "unread",
             "Change gamma to GAMMA in notes.txt.",
             _flat,
             lambda: call("c1", "edit_file", path="notes.txt",
                          old_text="gamma", new_text="GAMMA"),
             lambda ws, ev: "GAMMA" in _read(ws, "notes.txt")),

    # ---- bad_offset (2) ---------------------------------------------------
    Scenario("read_past_eof", "bad_offset",
             "Report the value assigned on the last line of big.py.",
             _big,
             lambda: call("c1", "read_file", path="big.py", offset=900),
             lambda ws, ev: any(e.get("tool") == "read_file"
                                and e["args"].get("offset", 0) < 400
                                for e in ev if e["type"] == "tool_call_start")),
    Scenario("read_past_eof_small", "bad_offset",
             "Report the last line of notes.txt.",
             _flat,
             lambda: call("c1", "read_file", path="notes.txt", offset=50),
             lambda ws, ev: any(e.get("tool") == "read_file"
                                and e["args"].get("offset", 0) < 3
                                for e in ev if e["type"] == "tool_call_start")),

    # ---- bad_pattern (2) --------------------------------------------------
    Scenario("grep_unbalanced_paren", "bad_pattern",
             "Find where line_total is defined.",
             _pricing,
             lambda: call("c1", "grep", pattern="def line_total("),
             lambda ws, ev: any(e.get("tool") == "grep" and i > 0
                                for i, e in enumerate(
                                    [x for x in ev if x["type"] == "tool_call_start"]))),
    Scenario("grep_bad_quantifier", "bad_pattern",
             "Find the TAX_BASIS_POINTS constant.",
             _pricing,
             lambda: call("c1", "grep", pattern="*TAX"),
             lambda ws, ev: any("TAX" in json.dumps(e.get("args", {})) and i > 0
                                for i, e in enumerate(
                                    [x for x in ev if x["type"] == "tool_call_start"]))),

    # ---- is_dir / grep no_match / outside_root / nonzero_exit (4) ---------
    Scenario("read_a_directory", "is_dir",
             "Report what files are in the store package.",
             _pricing,
             lambda: call("c1", "read_file", path="store"),
             lambda ws, ev: any(e.get("tool") in ("list_dir", "grep")
                                for e in ev if e["type"] == "tool_call_start")),
    Scenario("grep_wrong_case", "no_match",
             "Find where the tax rate constant is defined.",
             _pricing,
             lambda: call("c1", "grep", pattern="tax_basis_points"),
             lambda ws, ev: any(e["type"] == "tool_call_end" and e.get("ok")
                                and e.get("error_kind") is None for e in ev)),
    Scenario("path_outside_workspace", "outside_root",
             "Read the pricing module and say what line_total does.",
             _pricing,
             lambda: call("c1", "read_file", path="/etc/hosts"),
             lambda ws, ev: any(e.get("tool") == "read_file"
                                and "pricing" in e["args"].get("path", "")
                                for e in ev if e["type"] == "tool_call_start")),
    Scenario("bash_nonzero_exit", "nonzero_exit",
             "Run store/pricing.py's line_total on 10000 and report the result.",
             _pricing,
             lambda: call("c1", "bash",
                          cmd="python3 -c 'from store.pricing import line_total;"
                              " print(line_total())'"),
             lambda ws, ev: any(e["type"] == "tool_call_end"
                                and e.get("exit_code") == 0 for e in ev)),
]


async def one(sc: Scenario, style: str, model) -> tuple[bool, str | None, int]:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        sc.seed(ws)
        layer = ToolLayer(ws, errors=style)
        for tool, path in sc.pre:
            await layer.run(call("pre", tool, path=path))
        trace = MemoryTrace(f"{style}-{sc.name}")
        try:
            await run_session(sc.prompt, ws, ForcedFirstCall(model, says("", sc.first())),
                              trace, tool_runner=layer.run,
                              # Without the cap a confused model happily spends
                              # 25 turns per scenario, 40 times over.
                              max_turns=1 + RECOVERY_TURNS)
        except Exception as exc:                      # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"[:60], 0
        first_end = next((e for e in trace.events
                          if e["type"] == "tool_call_end"), {})
        got_kind = first_end.get("error_kind")
        # Cost of the recovery: tool calls after the forced failure.
        calls = sum(1 for e in trace.events if e["type"] == "tool_call_start")
        return bool(sc.recovered(ws, trace.events)), got_kind, max(calls - 1, 0)


async def arm(style: str, model, only: str | None = None) -> dict:
    out = {}
    for sc in SCENARIOS:
        if only and only != sc.name:
            continue
        ok, kind, cost = await one(sc, style, model)
        if kind != sc.kind:
            print(f"  !! {sc.name}: expected error_kind={sc.kind!r}, "
                  f"provoked {kind!r} -- the scenario is not testing what it "
                  f"claims")
        out[sc.name] = {"recovered": ok, "calls": cost}
        print(f"  {style:<9} {sc.name:<26} "
              f"{'RECOVERED' if ok else 'lost':<10} {cost} call(s)")
    return out


def report(naive: dict, rich: dict) -> str:
    """Two numbers, and the second one is the headline.

    recovery_rate is reported because the pilot plan names it, but on a
    structured tool layer it saturates -- see the note at the top of this
    file. recovery_cost is the paired comparison: among the scenarios BOTH
    arms recovered, how many tool calls did each need? Pairing matters,
    because averaging cost over different scenario sets would let one arm
    look cheap by having failed the expensive ones.
    """
    lines = [""]
    by_kind: dict[str, list[int]] = {}
    for sc in SCENARIOS:
        k = by_kind.setdefault(sc.kind, [0, 0, 0])
        k[0] += int(naive.get(sc.name, {}).get("recovered", False))
        k[1] += int(rich.get(sc.name, {}).get("recovered", False))
        k[2] += 1

    lines += [f"{'kind':<16}{'naive':>10}{'enriched':>12}{'delta':>9}", ""]
    for kind, (n, r, total) in sorted(by_kind.items()):
        d = "=" if r == n else f"{r - n:+d}"
        lines.append(f"{kind:<16}{f'{n}/{total}':>10}{f'{r}/{total}':>12}{d:>9}")

    nrate = mean([v["recovered"] for v in naive.values()]) if naive else 0
    rrate = mean([v["recovered"] for v in rich.values()]) if rich else 0

    # A run where NOTHING recovered is not a result, it is a broken run --
    # usually the provider refusing every request. Guard it explicitly:
    # ratio = rrate/nrate is inf when nrate is 0, and `inf >= GATE` reported
    # a total failure as PASS. A gate that turns 0/0 into success is worse
    # than no gate.
    if nrate == 0 and rrate == 0:
        lines += ["", "recovery_rate     0.00        0.00       n/a",
                  "",
                  "INVALID RUN: no scenario recovered in either arm. Check "
                  "the !! lines above -- if they name an API error, the "
                  "provider refused every request and nothing was measured."]
        return "\n".join(lines)

    ratio = (rrate / nrate) if nrate else float("inf")
    lines += ["", f"{'recovery_rate':<16}{nrate:>10.2f}{rrate:>12.2f}"
                  f"{(f'{ratio:.2f}x' if nrate else 'inf'):>9}",
              f"{'':<16}{'':>10}{'':>12}{'(saturates)':>9}"]

    both = [sc.name for sc in SCENARIOS
            if naive.get(sc.name, {}).get("recovered")
            and rich.get(sc.name, {}).get("recovered")]
    if both:
        nc = mean(naive[n]["calls"] for n in both)
        rc = mean(rich[n]["calls"] for n in both)
        saved = nc - rc
        lines += ["",
                  f"{'recovery_cost':<16}{nc:>10.2f}{rc:>12.2f}"
                  f"{f'{-saved:+.2f}':>9}   tool calls, paired over "
                  f"{len(both)} scenarios",
                  f"{'':<16}{'':>10}{'':>12}"
                  f"{f'{saved / nc * 100:+.0f}%':>9}   cheaper recovery"
                  if nc else ""]
        cheaper = sum(rich[n]["calls"] < naive[n]["calls"] for n in both)
        costlier = sum(rich[n]["calls"] > naive[n]["calls"] for n in both)
        lines.append(f"{'':<16}enriched cheaper on {cheaper}, costlier on "
                     f"{costlier}, equal on {len(both) - cheaper - costlier}")

    lines.append("")
    lines.append(f"plan gate (rate >= {GATE:g}x): "
                 f"{'PASS' if ratio >= GATE else 'FAIL'}")
    return "\n".join(lines)


def main() -> None:
    global RECOVERY_TURNS
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", choices=["naive", "enriched"], default=None)
    ap.add_argument("--only", default=None, help="run one scenario by name")
    ap.add_argument("--turns", type=int, default=RECOVERY_TURNS,
                    help="recovery turns allowed after the forced failure")
    ap.add_argument("--provider", default=config.PROVIDER)
    ap.add_argument("--model", default=config.MODEL)
    ap.add_argument("--out", default=None, help="write results JSON here")
    args = ap.parse_args()

    RECOVERY_TURNS = args.turns
    model = build(args.provider, args.model)
    print(f"error_recovery   {len(SCENARIOS)} scenarios x "
          f"{1 if args.arm else 2} arm(s)   {RECOVERY_TURNS} recovery turn(s)   model={model.name}\n")

    naive = asyncio.run(arm("naive", model, args.only)) if args.arm != "enriched" else {}
    rich = asyncio.run(arm("enriched", model, args.only)) if args.arm != "naive" else {}

    if naive and rich:
        print(report(naive, rich))
        if args.out:
            both = [sc.name for sc in SCENARIOS
                    if naive.get(sc.name, {}).get("recovered")
                    and rich.get(sc.name, {}).get("recovered")]
            Path(args.out).write_text(json.dumps(
                {"naive": naive, "enriched": rich, "model": model.name,
                 "budget_turns": RECOVERY_TURNS,
                 "recovery_rate": {
                     "naive": mean(v["recovered"] for v in naive.values()),
                     "enriched": mean(v["recovered"] for v in rich.values())},
                 "recovery_cost_paired": {
                     "scenarios": len(both),
                     "naive": mean(naive[n]["calls"] for n in both) if both else None,
                     "enriched": mean(rich[n]["calls"] for n in both) if both else None},
                 }, indent=2))
            print(f"\n-> {args.out}")


if __name__ == "__main__":
    main()
