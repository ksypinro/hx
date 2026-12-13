#!/usr/bin/env python3
"""Everything the M0 episode shows, taken from the m0 tag: writes out/data.js.

    python3 tutorial/milestones/m0/data.py          (from the hx checkout's root)

Nothing on screen is typed in by hand. Code comes from `git show m0:<file>`,
numbers from the snapshots M0 committed, the import graph from M0's source,
and the run from M0's own loop (tutorial/play.py: a real model's recorded
answers, real tools). Each check M0 promises is run again here, and the
script stops if one no longer holds, so the episode cannot show a claim the
tag does not back.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HX = HERE.parents[2]
TAG = "m0"
PY = os.environ.get("HX_TUTORIAL_PY", "/tmp/hx-tutorial-venv/bin/python")
FILES = ["core/trace.py", "core/tools.py", "core/config.py", "core/protocol.py",
         "core/providers.py", "core/model.py", "core/loop.py", "main.py",
         "evals/fake_model.py", "evals/run.py", "evals/test_smoke.py",
         "gym/g1_single/task.txt", "gym/g1_single/test.sh", "gym/g1_single/oracle.py",
         "gym/g1_single/workspace/calc.py"]

# The history M0's own smoke test renders through both adapters.
DIALECTS = """
import json
from core.protocol import AssistantStep, ToolStep, UserStep
from core.providers import AnthropicMessagesClient, OpenAIChatClient
from evals.fake_model import call, says
history = [
    UserStep("fix it"),
    AssistantStep(says("", call("c1", "run_bash", cmd="ls"), call("c2", "run_bash", cmd="pwd"))),
    ToolStep("c1", "run_bash", "exit=0\\na.py"),
    ToolStep("c2", "run_bash", "exit=0\\n/ws"),
]
print(json.dumps({"openai": OpenAIChatClient._messages("SYS", history),
                  "anthropic": AnthropicMessagesClient._messages(history)}))
"""

VERIFIER = ("from pathlib import Path; from evals.run import check_verifier; "
            "print(check_verifier(Path('gym/g1_single').resolve()))")


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(HX), *args], capture_output=True, text=True,
                          check=True).stdout


def clean_env() -> dict:
    """No API keys, no HX_* settings: the old code runs with nothing to spend."""
    env = {k: v for k, v in os.environ.items()
           if not re.search(r"(API_KEY|TOKEN|SECRET)$", k) and not k.startswith("HX_")}
    env.update(LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8", PYTHONDONTWRITEBYTECODE="1")
    return env


def run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, env=clean_env(), capture_output=True, text=True,
                          timeout=300)


def must(ok: bool, what: str) -> None:
    if not ok:
        sys.exit(f"data: {what} -- the episode would show something the tag does not back")


def imports(root: Path) -> dict[str, list[str]]:
    """Which of hx's own files each module imports: the diagram's arrows are checked
    against this, so an arrow on screen is an import in the code."""
    out = {}
    for p in sorted([*root.glob("core/*.py"), root / "main.py", *root.glob("evals/*.py")]):
        rel = p.relative_to(root).as_posix()
        pkg = rel.rsplit("/", 1)[0] if "/" in rel else ""
        deps = set()
        for mod, names in re.findall(r"^from\s+([.\w]+)\s+import\s+(\([^)]*\)|[^\n]+)",
                                     p.read_text(encoding="utf-8"), re.M):
            words = re.findall(r"\w+", names)
            if mod == ".":
                deps |= {f"{pkg}/{n}.py" for n in words}
            elif mod.startswith("."):
                deps.add(f"{pkg}/{mod[1:].replace('.', '/')}.py")
            elif mod in ("core", "evals"):
                deps |= {f"{mod}/{n}.py" for n in words}
            elif mod.split(".")[0] in ("core", "evals"):
                deps.add(mod.replace(".", "/") + ".py")
        out[rel] = sorted(d for d in deps if (root / d).exists())
    return out


def main() -> None:
    root = Path(subprocess.run(["sh", str(HERE.parent / "lib" / "prepare.sh"), TAG], cwd=HX,
                               capture_output=True, text=True, check=True).stdout.strip())
    data: dict = {"tag": TAG}

    sha, subject = git("log", "-1", "--format=%h%x00%s", f"{TAG}^{{commit}}").strip().split("\0")
    data["commit"] = {"sha": sha, "subject": subject,
                      "stat": git("show", "--shortstat", "--format=", f"{TAG}^{{commit}}").strip(),
                      "count": int(git("rev-list", "--count", TAG).strip())}
    data["files"] = {f: git("show", f"{TAG}:{f}").splitlines() for f in FILES}
    # play.py is the episode's, not M0's: shown beside main.py, so read from the copy
    data["files"]["tutorial/play.py"] = (root / "tutorial" / "play.py").read_text(encoding="utf-8").splitlines()
    data["lines"] = {f: len(v) for f, v in data["files"].items()}
    data["imports"] = imports(root)
    data["snapshots"] = {p.stem: json.loads(p.read_text())
                         for p in sorted((root / "evals" / "snapshots").glob("*.json"))}

    smoke = run([PY, "evals/test_smoke.py"], root)
    must(smoke.returncode == 0, f"M0's smoke test failed:\n{smoke.stdout}{smoke.stderr}")
    data["smoke"] = smoke.stdout.splitlines()

    verifier = run([PY, "-c", VERIFIER], root)
    must(verifier.stdout.strip() == "ok", f"G1's grader check says {verifier.stdout.strip()!r}")
    data["verifier"] = verifier.stdout.strip()

    dialects = run([PY, "-c", DIALECTS], root)
    must(dialects.returncode == 0, f"rendering the dialects failed: {dialects.stderr}")
    data["dialects"] = json.loads(dialects.stdout)

    # The free run: M0's loop, a real model's recorded answers, real tools.
    ws, traces = root.parent / "g1-data", root.parent / "g1-data-traces"
    for p in (ws, traces):
        shutil.rmtree(p, ignore_errors=True)
    shutil.copytree(root / "gym" / "g1_single" / "workspace", ws)
    play = run([PY, "tutorial/play.py", "--task", "gym/g1_single/task.txt",
                "--workspace", str(ws), "--traces", str(traces)], root)
    must(play.returncode == 0, f"play.py failed: {play.stderr}")
    result = json.loads(play.stdout)
    events = [json.loads(line) for line in
              next(traces.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()]
    grade = run(["bash", str(root / "gym" / "g1_single" / "test.sh")], ws)
    must(grade.returncode == 0, f"the grader failed the replayed fix: {grade.stdout}")
    moves = [json.loads(line) for line in
             (root / "tutorial" / "g1_moves.jsonl").read_text(encoding="utf-8").splitlines()]
    recorded_task = next(e["task"] for e in moves if e["type"] == "session_start")
    must(recorded_task.strip() == "\n".join(data["files"]["gym/g1_single/task.txt"]).strip(),
         "the recorded session was given a different G1 task than M0's")
    data["replay"] = {"result": result, "events": events, "grade": grade.stdout.strip(),
                      "calc_after": (ws / "calc.py").read_text(encoding="utf-8").splitlines(),
                      "recorded": {k: moves[0].get(k) for k in ("model", "provider", "harness")}}

    out = HERE / "out"
    out.mkdir(exist_ok=True)
    (out / "data.js").write_text("window.M = " + json.dumps(data, ensure_ascii=False) + ";\n",
                                 encoding="utf-8")
    print(f"data: {out / 'data.js'}  ({len(events)} trace events, smoke ok, grader {data['verifier']},"
          f" replay {result['stop_reason']} in {result['turns']} turns, {grade.stdout.strip()})")


if __name__ == "__main__":
    main()
