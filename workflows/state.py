"""M8 -- the state of a multi-shift build, on disk in <workspace>/.hx/.

The harness writes it; the agent reads it (curriculum 3.1: "written down
somewhere durable and discoverable by a cold reader"). features.json's
SCOPE is the initializer's and is validated once; its statuses are the
harness's, set only after running a check. progress.log is append-only
(3.3: a rewritten progress file "invites the model to quietly delete
inconvenient entries"). run.json is the loop's own counters, replaced
atomically, so a crash at any instant leaves the old file or the new one --
never half of each.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from core import egress
from core.sandbox import safe_env
from ext.hooks import hook_env, scrub

DIR = ".hx"
ENTRY_HEADS = ("shift ", "STOP ", "DONE ")
TODO, DONE = "todo", "done"
# The only shape a check may have. The plan is model-written, so a check is
# never handed to a shell: it is parsed into argv, or refused.
CHECK = re.compile(r"python3 -m unittest (tests\.test_\w+)")
CHECK_TIMEOUT_S = 120


@dataclass
class Feature:
    id: str
    title: str
    acceptance: list
    check: str
    depends_on: list = field(default_factory=list)
    status: str = TODO

    @property
    def module(self) -> str:
        m = CHECK.fullmatch(self.check.strip())
        if not m:
            raise ValueError(f"{self.id}: not a valid check: {self.check!r}")
        return m.group(1)


def atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)             # atomic on POSIX: old or new, never torn


# ---------- running a check --------------------------------------------------

@dataclass(frozen=True)
class CheckResult:
    ok: bool
    passed: int                       # tests that passed
    ran: int
    first_failure_id: str = ""
    first_failure_line: str = ""
    output: str = ""

    def tail(self, lines: int = 30) -> str:
        return "\n".join(self.output.strip().splitlines()[-lines:])


HEADER = re.compile(r"^(FAIL|ERROR): (\S+)(?: \(([\w.]+)\))?", re.M)
EXC = re.compile(r"^(\w+(?:Error|Exception|Exit)\b.*)$", re.M)


def parse_unittest(code: int, output: str) -> CheckResult:
    ran = re.search(r"^Ran (\d+) tests?", output, re.M)
    n = int(ran.group(1)) if ran else 0
    bad = re.search(r"FAILED \(([^)]*)\)", output)
    fails = sum(int(x) for x in re.findall(r"(?:failures|errors)=(\d+)", bad.group(1))) if bad else 0
    fid = line = ""
    h = HEADER.search(output)
    if h:
        fid = h.group(3) or h.group(2)
        # The failure's OWN line: the first exception line after its header.
        # Not the output's last line -- unittest ends a failure with a diff,
        # and the prototype logged "+ LEDGER REPORT", which said nothing.
        e = EXC.search(output, h.end())
        # unittest wraps an import failure; the cause is the NEXT exception line.
        if e and e.group(1).startswith("ImportError: Failed to import test module"):
            e = EXC.search(output, e.end()) or e
        line = e.group(1).strip()[:200] if e else ""
    elif code != 0:
        e = EXC.search(output)
        line = e.group(1).strip()[:200] if e else (output.strip().splitlines() or [""])[-1][:200]
    ok = code == 0 and n > 0
    return CheckResult(ok=ok, passed=max(0, n - fails) if n else 0, ran=n,
                       first_failure_id=fid, first_failure_line=line, output=output)


def run_check(ws: Path, check: str | list[str]) -> CheckResult:
    """One or more validated checks, as ONE unittest invocation, no shell."""
    checks = [check] if isinstance(check, str) else list(check)
    mods = []
    for c in checks:
        m = CHECK.fullmatch(c.strip())
        if not m:
            return CheckResult(False, 0, 0, "", f"not a valid check: {c!r}", "")
        mods.append(m.group(1))
    try:
        # M9: a feature check imports the workspace's tests, the attacker's
        # tests/__init__.py included, so it runs inside the egress sandbox.
        with egress.contained(["python3", "-m", "unittest", *mods], Path(ws)) as (argv, extra):
            p = subprocess.run(argv, cwd=ws, capture_output=True, text=True,
                               stdin=subprocess.DEVNULL,       # M15: never hx's stdin
                               timeout=CHECK_TIMEOUT_S, env=hook_env(Path(ws)) | extra)
    except subprocess.TimeoutExpired:
        return CheckResult(False, 0, 0, "", f"timed out after {CHECK_TIMEOUT_S}s", "")
    # Workspace paths out: this output reaches the brief, the progress log and
    # so the next shift's recorded opening message (M4's volatile-value rule;
    # M6 found the same leak through a hook).
    return parse_unittest(p.returncode, scrub(p.stdout + p.stderr, Path(ws), {}))


# ---------- the state directory ------------------------------------------------

class State:
    def __init__(self, workspace: Path):
        self.ws = Path(workspace)
        self.dir = self.ws / DIR
        self.dir.mkdir(exist_ok=True)

    @property
    def has_plan(self) -> bool:
        return (self.dir / "features.json").exists()

    # ---- the feature list ------------------------------------------------
    def raw(self) -> list[dict]:
        return json.loads((self.dir / "features.json").read_text())

    def features(self) -> list[Feature]:
        return [Feature(**{k: f[k] for k in Feature.__dataclass_fields__ if k in f})
                for f in self.raw()]

    def feature(self, fid: str) -> Feature:
        return next(f for f in self.features() if f.id == fid)

    def set_status(self, fid: str, status: str) -> None:
        """The ONLY mutation after initialisation: scope stays the planner's.
        Edits the raw JSON in place, so a field the initializer added and the
        dataclass does not know survives."""
        raw = self.raw()
        for f in raw:
            if f["id"] == fid:
                f["status"] = status
        atomic_write(self.dir / "features.json", json.dumps(raw, indent=1) + "\n")

    def scope_sha(self) -> str:
        """Everything but the statuses. Recorded at init; a change later means
        something other than the harness rewrote the plan."""
        scope = [{k: v for k, v in f.items() if k != "status"} for f in self.raw()]
        return hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()[:16]

    def next_feature(self) -> Feature | None:
        fs = self.features()
        done = {f.id for f in fs if f.status == DONE}
        return next((f for f in fs if f.status != DONE
                     and all(d in done for d in f.depends_on)), None)

    # ---- the log ----------------------------------------------------------
    def log(self, entry: str) -> None:
        with open(self.dir / "progress.log", "a", encoding="utf-8") as f:
            f.write(entry.rstrip() + "\n")
            f.flush()
            os.fsync(f.fileno())

    def last_entries(self, n: int = 4) -> list[str]:
        p = self.dir / "progress.log"
        if not p.exists():
            return []
        # An entry starts at one of the harness's own headers; its NEXT section
        # and indented lines belong to it.
        entries, cur = [], []
        for line in p.read_text().splitlines():
            if line.startswith(ENTRY_HEADS) and cur:
                entries.append("\n".join(cur))
                cur = []
            cur.append(line)
        if cur:
            entries.append("\n".join(cur))
        return entries[-n:]

    # ---- the loop's counters ------------------------------------------------
    def run(self) -> dict:
        p = self.dir / "run.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def save_run(self, run: dict) -> None:
        atomic_write(self.dir / "run.json", json.dumps(run, indent=1) + "\n")

    # ---- git as memory (3.3) ------------------------------------------------
    def git(self, *args) -> str:
        r = subprocess.run(["git", "-c", "user.name=hx", "-c", "user.email=hx@localhost",
                            "-c", "commit.gpgsign=false", *args],
                           cwd=self.ws, capture_output=True, text=True,
                           # The workspace's .git is the agent's to write: a
                           # .git/hooks/pre-commit runs on the next commit,
                           # so git gets the scrubbed environment too.
                           env=safe_env(self.ws))
        return r.stdout.strip()

    def git_init(self) -> None:
        if not (self.ws / ".git").exists():
            self.git("init", "-q")
            self.commit("start: the workspace as given")

    def untracked(self) -> list[str]:
        """New files git does not ignore, outside .hx/: what a shift left lying around."""
        out = self.git("status", "--porcelain", "--untracked-files=all")
        return sorted(l[3:] for l in out.splitlines()
                      if l.startswith("?? ") and not l[3:].startswith(DIR + "/"))

    def commit(self, message: str, trace_ids=()) -> str | None:
        self.git("add", "-A")
        if not self.git("status", "--porcelain"):
            return None                       # nothing changed: no empty commit
        self.git("commit", "-q", "-m", message)
        sha = self.git("rev-parse", "--short", "HEAD")
        if trace_ids:                         # git log is the progress record;
            self.git("notes", "add", "-f", "-m",   # notes say which sessions made it
                     "hx-trace: " + " ".join(trace_ids), sha)
        return sha
