"""M22 -- documentation that runs (spec CLI-4, CLI-6; walkthrough M22 section 17).

  generated   every generated page equals what the code generates now
              ("docs/config.md is stale: run python -m evals.docs --write")
  executed    every ```bash block after `<!-- run -->` runs in a fresh
              workspace and HX_HOME, with `hx` on PATH and a recorded model
              (`<!-- run script=NAME -->`: evals/docs_scripts/NAME.json); it
              must exit 0 and print each `<!-- expect: TEXT -->` that follows
  live        blocks marked `<!-- live -->` need a key or the network: listed
              and counted, never run -- each is a promise this suite cannot keep
  links       every relative link in README.md and docs/ resolves
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]
BLOCK = re.compile(r"<!-- (run|live)(?: script=([\w-]+))? -->\n```bash\n(.*?)```\n"
                   r"((?:<!-- expect: .*? -->\n)*)", re.S)
EXPECT = re.compile(r"<!-- expect: (.*?) -->")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def blocks():
    for p in PAGES:
        for m in BLOCK.finditer(p.read_text(encoding="utf-8")):
            yield p, m.group(1), m.group(2), m.group(3), EXPECT.findall(m.group(4))


def run_block(code: str, script: str | None) -> subprocess.CompletedProcess:
    td = Path(tempfile.mkdtemp(prefix="hx-docs-"))
    ws, home, bin_ = td / "ws", td / "home", td / "bin"
    for d in (ws, home, bin_):
        d.mkdir()
    shim = bin_ / "hx"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -P "{ROOT / "hx.py"}" "$@"\n')
    shim.chmod(0o755)
    model = ROOT / "evals" / "docs_scripts" / f"{script}.json" if script else None
    if model is None:
        model = td / "ok.json"
        model.write_text('{"turns": [{"text": "ok"}]}')
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "HX_HOME": str(home),
           "HX_PROVIDER": "script", "HX_MODEL": str(model), "HX_SANDBOX": "host"}
    for k in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        env.pop(k, None)
    return subprocess.run(["bash", "-e", "-o", "pipefail", "-c", code], cwd=ws, env=env,
                          capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)


def test_generated_pages_are_current():
    import docs as gen
    bad = gen.stale()
    assert not bad, "\n".join(f"{b} is stale: run python -m evals.docs --write" for b in bad)


def test_every_run_block_runs():
    ran, live = 0, []
    for page, kind, script, code, expects in blocks():
        where = f"{page.relative_to(ROOT)}: {code.splitlines()[0][:60]}"
        if kind == "live":
            live.append(where)
            continue
        r = run_block(code, script)
        assert r.returncode == 0, f"{where}\nexit {r.returncode}\n{r.stdout[-800:]}\n{r.stderr[-800:]}"
        for e in expects:
            assert e in r.stdout, f"{where}: expected {e!r} in\n{r.stdout[-800:]}"
        ran += 1
    assert ran >= 6, ran
    test_every_run_block_runs.measured = {"ran": ran, "live (not run)": len(live)}


def test_relative_links_resolve():
    missing = []
    for p in PAGES:
        for target in LINK.findall(p.read_text(encoding="utf-8")):
            if "://" in target or target.startswith("mailto:"):
                continue
            if not (p.parent / target).exists():
                missing.append(f"{p.relative_to(ROOT)} -> {target}")
    assert not missing, missing


def test_a_block_that_fails_is_caught():
    """The control: a run block that exits 1, or lacks its expected text, fails."""
    assert run_block("hx --version\nfalse\n", None).returncode != 0
    r = run_block("hx --version\n", None)
    assert r.returncode == 0 and "hx 1.5.0" in r.stdout, r.stdout


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}" + (f"  {fn.measured}" if hasattr(fn, "measured") else ""))
    print(f"docs: PASS  ({time.monotonic() - t0:.1f}s)")
