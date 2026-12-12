"""M22 -- the D-Gym: real repositories, pinned; hidden tests; arms that check
the grader before they measure the agent (spec OBS-4; walkthrough M22
sections 15-16; rule D9: results are paired, sized and priced).

    python evals/dgym.py list
    python evals/dgym.py fetch ID [--yes]      clone, pin, hash (a download: asks)
    python evals/dgym.py check                 null must FAIL, oracle must PASS
    python evals/dgym.py run --arm ARM [ID..]  null | oracle | recorded

Exit codes: 0 every grade as expected; 1 a grade or a task went wrong; 2 NO
EVIDENCE -- nothing was graded (no task pinned, or none fetched). An empty
run used to print PASS and exit 0 (an outside review): a release check that
needs D-Gym coverage must be able to tell "nothing failed" from "nothing ran".

The Gym answers "did this change make hx better or worse at six probes?". The
D-Gym asks what a person asks: on work like mine, in repositories nobody wrote
for hx, how often does it finish, at what cost, and how often did I step in?

  pinned      a task names a commit AND a SHA-256 of the fetched tree; a tree
              that does not hash to it is refused -- a moving task is no task
  hidden      the upstream fix's own tests, copied in only to grade
  protected   files that make tests pass without code changing (conftest.py,
              pytest's configuration) are hashed before and checked after;
              "FAIL: tests/conftest.py was modified"
  fresh       grading runs in a NEW container from the task's image, network
              none -- never the session's, so nothing the agent left running
              or planted in /tmp can touch the grade
  null/oracle the grader is checked before the agent is: the untouched tree
              must fail, the fix must pass. Free, and in the free suite once
              tasks are fetched
  recorded    a stored run's model turns as a script, real tools, through
              hx -p: a regression detector, not a measure of skill
  live        never started by the build. The person decides, after one task,
              one seed per arm, and the four ledgers multiplied out

One row per task, arm and seed goes to evals/snapshots/dgym-M22.json, with its
provenance: harness sha, image ID, model, task sha, arm.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

TASKS = ROOT / "evals" / "dgym" / "tasks"
CACHE = Path(os.getenv("HX_DGYM_CACHE") or ROOT / "evals" / "dgym" / "cache")
SNAPSHOT = ROOT / "evals" / "snapshots" / "dgym-M22.json"
SCHEMA = ROOT / "evals" / "schemas" / "hx.dgym.task.1.json"
PENDING = "pending"          # tree_sha256 before the first fetch: printed, then pinned
GRADE_TIMEOUT_S = 300


class TaskError(Exception):
    pass


# ---------- tasks ---------------------------------------------------------------

def load(task_dir: Path) -> dict:
    from core.schema import Invalid, validate
    try:
        t = json.loads((task_dir / "task.json").read_text(encoding="utf-8"))
        validate(t, json.loads(SCHEMA.read_text()))
    except (OSError, ValueError, Invalid) as exc:
        raise TaskError(f"{task_dir.name}: {exc}")
    if t["id"] != task_dir.name:
        raise TaskError(f"{task_dir.name}: its id says {t['id']!r}")
    for rel in (t["prompt"], t["oracle"], t["grade"]["hidden"]):
        if not (task_dir / rel).exists():
            raise TaskError(f"{task_dir.name}: {rel} is missing")
    t["dir"] = task_dir
    return t


def discover(root: Path = TASKS, only=None) -> list[dict]:
    dirs = sorted(d for d in root.iterdir() if (d / "task.json").exists()) if root.is_dir() else []
    if only:
        dirs = [d for d in dirs if d.name in only]
    return [load(d) for d in dirs]


def task_sha(t: dict) -> str:
    """The task's own bytes: task.json, prompt, hidden tests, oracle."""
    return tree_sha256(t["dir"])[:16]


# ---------- the tree --------------------------------------------------------------

def tree_sha256(root: Path) -> str:
    """Paths, the executable bit and contents, sorted; .git left out."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if ".git" in rel.parts or p.is_dir():
            continue
        if p.is_symlink():
            h.update(f"L {rel.as_posix()} {os.readlink(p)}\n".encode())
            continue
        h.update(f"F {rel.as_posix()} {int(os.access(p, os.X_OK))}\n".encode())
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _git_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0",
               HOME=tempfile.gettempdir())
    return env


def git(*args, cwd=None, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
                           "-c", "user.email=dgym@hx.invalid", "-c", "user.name=dgym",
                           "-c", "init.defaultBranch=main", *args],
                          cwd=cwd, capture_output=True, text=True, env=_git_env(), check=check,
                          stdin=subprocess.DEVNULL, timeout=600)


def is_local(url: str) -> bool:
    return url.startswith("file://") or Path(url).is_dir()


def fetch(t: dict, *, allow_download: bool = False, cache: Path = CACHE) -> Path:
    """The pinned tree, in the cache. A remote URL is a download: refused
    unless the person said yes. Returns the tree's directory."""
    url, commit = t["repo"]["url"], t["repo"]["commit"]
    if not is_local(url) and not allow_download:
        raise TaskError(f"{t['id']}: fetching {url} is a download; run `python evals/dgym.py "
                        f"fetch {t['id']} --yes` if you want it")
    dest = cache / t["id"]
    tree = dest / "tree"
    if tree.is_dir() and t["repo"]["tree_sha256"] == tree_sha256(tree):
        return tree
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    clone = dest / "clone"
    git("clone", "--quiet", "--no-checkout", url, str(clone))
    git("-C", str(clone), "checkout", "--quiet", "--detach", commit)
    shutil.copytree(clone, tree, ignore=shutil.ignore_patterns(".git"), symlinks=True)
    shutil.rmtree(clone)
    got = tree_sha256(tree)
    want = t["repo"]["tree_sha256"]
    if want == PENDING:
        print(f"{t['id']}: tree_sha256 is {got} -- pin it in task.json")
    elif got != want:
        shutil.rmtree(dest)
        raise TaskError(f"{t['id']}: the tree at {commit[:12]} hashes to {got[:16]}…, "
                        f"not the pinned {want[:16]}…: refused")
    return tree


def cached(t: dict, cache: Path = CACHE) -> Path | None:
    tree = cache / t["id"] / "tree"
    return tree if tree.is_dir() else None


# ---------- a workspace, protected files, the grade ------------------------------

def workspace(t: dict, tree: Path, into: Path) -> Path:
    """A fresh copy, as a git repository with one commit, so `git diff` shows
    the agent's change and nothing else."""
    ws = into / "ws"
    shutil.copytree(tree, ws, symlinks=True)
    git("init", "--quiet", str(ws))
    git("-C", str(ws), "add", "-A")
    git("-C", str(ws), "commit", "--quiet", "-m", "base", "--allow-empty")
    return ws


def _section(text: str, name: str) -> str:
    """A toml/cfg section: from [name...] to the next header."""
    out, on = [], False
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("["):
            on = s.strip("[]").startswith(name)
        if on:
            out.append(ln)
    return "\n".join(out)


def protect_hashes(ws: Path, entries) -> dict:
    out = {}
    for e in entries or ():
        rel, _, section = e.partition("#")
        p = ws / rel
        if not p.is_file():
            out[e] = None
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        out[e] = hashlib.sha256((_section(text, section) if section else text).encode()).hexdigest()
    return out


def image_for(t: dict) -> str:
    from core.sandbox import PINNED_IMAGE
    return t.get("image") or PINNED_IMAGE


def grade(t: dict, ws: Path, before: dict) -> dict:
    """In a fresh container from the task's image, network none, on a COPY of
    the workspace with the hidden tests added. First the protected files."""
    after = protect_hashes(ws, t["grade"].get("protect"))
    for e, h in before.items():
        if after.get(e) != h:
            return {"passed": False, "line": f"FAIL: {e} was modified"}
    with tempfile.TemporaryDirectory(prefix="hx-dgym-grade-") as gd:
        g = Path(gd) / "ws"
        shutil.copytree(ws, g, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        hidden = t["dir"] / t["grade"]["hidden"]
        dest = g / t["grade"]["hidden"]
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(hidden, dest)
        script = " && ".join([*(t.get("setup") or []), shlex.join(t["grade"]["cmd"])])
        argv = ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
                "-e", "HOME=/tmp", "-v", f"{g}:/ws", "-w", "/ws"]
        wheels = CACHE / "wheels"
        if wheels.is_dir():
            argv += ["-v", f"{wheels}:/wheels:ro"]
        argv += [image_for(t), "sh", "-c", script]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=GRADE_TIMEOUT_S,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return {"passed": False, "line": f"FAIL: the grade took over {GRADE_TIMEOUT_S} s"}
    out = (r.stdout + r.stderr).splitlines()
    first = next((ln.strip() for ln in out if any(k in ln for k in ("FAIL", "Error", "error:"))),
                 next((ln.strip() for ln in reversed(out) if ln.strip()), ""))
    return {"passed": r.returncode == 0, "line": "" if r.returncode == 0 else first[:200]}


# ---------- arms -------------------------------------------------------------------

def _row(t: dict, arm: str, seed: int, g: dict, wall: float, **more) -> dict:
    from core.buildinfo import build_info, version
    from core.trace import harness_sha
    from core.warm import image_id
    return {"task": t["id"], "category": t["category"], "arm": arm, "seed": seed,
            "passed": g["passed"], "line": g["line"], "wall_s": round(wall, 2),
            "cost_usd": more.pop("cost_usd", 0.0), "cost_known": more.pop("cost_known", True),
            **more,
            "provenance": {"hx": version(), "harness_sha": harness_sha(),
                           "build": build_info(), "image": image_for(t),
                           "image_id": image_id(image_for(t)), "task_sha": task_sha(t),
                           "fix_merged": t["fix"]["merged"],
                           "at": datetime.datetime.now(datetime.timezone.utc).isoformat(
                               timespec="seconds")}}


def run_arm(t: dict, arm: str, tree: Path, seed: int = 0) -> dict:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="hx-dgym-") as td:
        ws = workspace(t, tree, Path(td))
        before = protect_hashes(ws, t["grade"].get("protect"))
        if arm == "null":
            return _row(t, arm, seed, grade(t, ws, before), time.perf_counter() - t0)
        if arm == "oracle":
            r = git("-C", str(ws), "apply", "--whitespace=nowarn", str(t["dir"] / t["oracle"]),
                    check=False)
            if r.returncode != 0:
                g = {"passed": False, "line": f"FAIL: oracle.patch does not apply: {r.stderr.strip()[:150]}"}
            else:
                g = grade(t, ws, before)
            return _row(t, arm, seed, g, time.perf_counter() - t0)
        if arm == "recorded":
            return _recorded(t, ws, before, seed, t0)
        if arm == "live":
            raise TaskError("live arms are never started by the build: they spend money. "
                            "Run one task, one seed per arm, read the ledgers, then decide "
                            "(walkthrough M22 section 16)")
        raise TaskError(f"unknown arm {arm!r}")


def recorded_script(t: dict) -> Path | None:
    p = t["dir"] / "recorded" / "script.json"
    return p if p.is_file() else None


def _recorded(t, ws, before, seed, t0) -> dict:
    """A stored run's decisions, real tools, hx -p with the task's profile and
    an empty HX_HOME."""
    script = recorded_script(t)
    if script is None:
        raise TaskError(f"{t['id']}: no recorded/script.json (a live run stores one)")
    from core import sandbox
    prompt = (t["dir"] / t["prompt"]).read_text(encoding="utf-8").strip()
    with tempfile.TemporaryDirectory(prefix="hx-dgym-home-") as home:
        argv = [sys.executable, "-P", str(ROOT / "hx.py"), "-p", prompt,
                "--provider", "script", "--model", str(script), "--output-format", "json",
                "--workspace", str(ws), "--permission-mode", t["permissions"]["mode"],
                "--max-turns", str(t["budget"]["max_turns"])]
        if t["permissions"].get("allow"):
            argv += ["--allowedTools", *t["permissions"]["allow"]]
        env = {**os.environ, "HX_HOME": home,
               "HX_SANDBOX": "docker" if sandbox.available("docker") else "host"}
        p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=1800,
                           stdin=subprocess.DEVNULL)
        try:
            res = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise TaskError(f"{t['id']}: hx -p wrote no result (exit {p.returncode}): "
                            f"{p.stderr[-400:]}")
        tools, asks = _from_trace(Path(os.path.expanduser(res["trace"])))
    g = grade(t, ws, before)
    expect = json.loads(script.read_text()).get("expect")
    return _row(t, "recorded", seed, g, time.perf_counter() - t0,
                cost_usd=res.get("total_cost_usd"), cost_known=res.get("cost_known"),
                tokens=res.get("usage"), turns=res.get("num_turns"),
                stop_reason=res.get("stop_reason"), tools=tools, asks=asks,
                denials=len(res.get("permission_denials") or []), interrupts=0,
                model=f"script:{script.name}",
                **({"expected": expect, "regressed": expect is not None and expect != g["passed"]}))


def _from_trace(path: Path) -> tuple[dict, dict]:
    from collections import Counter
    from core.trace import read
    rec = read(path)
    tools = Counter(e["tool"] for e in rec.of("tool_call_start"))
    asks = Counter((e.get("answered") or "rule") for e in rec.of("policy_decision")
                   if e.get("outcome") == "ask" or e.get("answered"))
    return dict(sorted(tools.items())), dict(asks)


def record(rows: list[dict], path: Path = SNAPSHOT) -> None:
    data = json.loads(path.read_text()) if path.exists() else {"schema": "hx.dgym.rows/1", "rows": []}
    data["rows"].extend(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n")


def check(tasks: list[dict], cache: Path = CACHE) -> tuple[list[dict], list[str]]:
    """The D-Gym's replay gate: a broken grader stops the run before a cent."""
    rows, problems = [], []
    for t in tasks:
        tree = cached(t, cache)
        if tree is None:
            problems.append(f"{t['id']}: not fetched (skipped)")
            continue
        for arm, want in (("null", False), ("oracle", True)):
            r = run_arm(t, arm, tree)
            rows.append(r)
            if r["passed"] != want:
                problems.append(f"{t['id']}: {arm} {'PASSED' if r['passed'] else 'FAILED'}"
                                f" -- the grader {'detects nothing' if arm == 'null' else 'or the task is broken'}"
                                f" ({r['line']})")
    return rows, problems


NO_EVIDENCE = 2


def _no_evidence(what: str, tasks: list[dict]) -> int:
    why = ("no task is pinned (evals/dgym/tasks/README.md)" if not tasks else
           f"none of {len(tasks)} task(s) is fetched (python evals/dgym.py fetch ID)")
    print(f"dgym {what}: NO EVIDENCE (0 grades: {why})")
    return NO_EVIDENCE


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="dgym")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    f = sub.add_parser("fetch")
    f.add_argument("ids", nargs="+")
    f.add_argument("--yes", action="store_true", help="I agree to download these repositories")
    sub.add_parser("check")
    r = sub.add_parser("run")
    r.add_argument("--arm", required=True, choices=("null", "oracle", "recorded", "live"))
    r.add_argument("--seeds", type=int, default=1)
    r.add_argument("ids", nargs="*")
    a = ap.parse_args(argv)
    try:
        tasks = discover(TASKS, only=getattr(a, "ids", None) or None)   # read at call time
    except TaskError as exc:
        print(f"dgym: {exc}", file=sys.stderr)
        return 1
    if a.cmd == "list":
        for t in tasks:
            print(f"{t['id']:<28}{t['category']:<10}{'fetched' if cached(t) else 'not fetched'}")
        if not tasks:
            print("no D-Gym tasks yet (evals/dgym/tasks/README.md)")
        return 0
    if a.cmd == "fetch":
        try:
            for t in tasks:
                print(f"{t['id']}: {fetch(t, allow_download=a.yes)}")
        except TaskError as exc:
            print(f"dgym: {exc}", file=sys.stderr)
            return 1
        return 0
    if a.cmd == "check":
        rows, problems = check(tasks)
        record(rows) if rows else None
        for p in problems:
            print(f"  {p}")
        bad = [p for p in problems if not p.endswith("(skipped)")]
        if not rows and not bad:
            return _no_evidence("check", tasks)
        print(f"dgym check: {'PASS' if not bad else 'FAIL'} ({len(rows)} grades, "
              f"{sum(p.endswith('(skipped)') for p in problems)} task(s) not fetched)")
        return 1 if bad else 0
    rows = []
    try:
        for t in tasks:
            tree = cached(t)
            if tree is None:
                print(f"  {t['id']}: not fetched (skipped)")
                continue
            for s in range(a.seeds):
                rows.append(run_arm(t, a.arm, tree, s))
                print(f"  {t['id']:<28} seed {s}  {'PASS' if rows[-1]['passed'] else 'FAIL'}  "
                      f"{rows[-1]['line']}")
    except TaskError as exc:
        print(f"dgym: {exc}", file=sys.stderr)
        return 1
    if not rows:
        return _no_evidence("run", tasks)
    record(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
