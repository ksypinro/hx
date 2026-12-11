"""M22 -- hx doctor: what is wrong before a session starts (spec CLI-5, CLI-4;
walkthrough M22 section 10; rules D2 and D3).

    hx doctor [--workspace DIR] [--json] [--online]

Every failure before the first model call looks the same to a person: the
session starts, or half-starts, and something they cannot see is wrong. The
doctor puts them on one screen, each with the fix in words.

Three rules:
  D3  read-only. Nothing here writes hx's state: no reaping, trusting,
      approving, pulling or chmod. A diagnostic that changes what it diagnoses
      answers differently the second time. (A contained MCP server it starts
      may write its own scratch folder, as it does in every session.)
  D2  the session's own functions: settings.read, trust.Store().state,
      mcp.config.load and the same probe `hx mcp list` uses. If the doctor and
      a session disagree, the doctor is wrong.
      Only what a session would start without asking: never an unapproved
      project server.

Each check is a function of a Ctx -- the seam the fixtures use (environment,
PATH, platform, a docker runner, an import timer), so a test can hand it a
fake home or a docker that exits 1 without touching the machine. A check that
crashes is a failed check, never a crashed doctor. --json writes hx.doctor/1;
the exit code is 1 when any check fails. Warnings never fail.

--online sends ONE tiny request with one tool to the configured model and
reports whether a tool call came back. It costs a fraction of a cent; the flag
is how a person chooses that.

Book: 1.8 (the observability plane).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

OK, WARN, FAIL = "ok", "warn", "fail"
MARK = {OK: "✓", WARN: "!", FAIL: "✗"}
SCHEMA = "hx.doctor/1"
STORAGE_WARN_GB = 5            # storage: a warning, never a failure


@dataclass
class Result:
    status: str                     # ok | warn | fail
    detail: str
    fix: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class Ctx:
    """Everything a check may look at, so a fixture can replace any of it."""
    ws: Path
    environ: dict
    platform: str = sys.platform
    version_info: tuple = tuple(sys.version_info[:3])
    online: bool = False
    import_ms: Callable[[], float] | None = None
    docker: Callable[[list[str]], subprocess.CompletedProcess] | None = None
    now: float = field(default_factory=time.time)

    @property
    def home(self) -> Path:
        from . import store
        return store.hx_home()

    def which(self, prog: str) -> str | None:
        return shutil.which(prog, path=self.environ.get("PATH", os.defpath))

    def run_docker(self, args: list[str]) -> subprocess.CompletedProcess:
        if self.docker is not None:
            return self.docker(args)
        exe = self.which("docker")
        if exe is None:
            return subprocess.CompletedProcess(args, 127, "", "docker: not on PATH")
        try:
            return subprocess.run([exe, *args], capture_output=True, text=True, timeout=8,
                                  env={**os.environ, "PATH": self.environ.get("PATH", "")})
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(args, 124, "", "docker did not answer in 8 s")

    def effective(self):
        """The settings every front end resolves -- read-only (no project folder made)."""
        from .profile import Profile, permissions_for
        perms, state = permissions_for(Profile(), self.ws)
        return perms.eff, state


CHECKS: list[tuple[str, Callable]] = []
# What each check means, for the generated troubleshooting guide (docs/).
DOCS: dict[str, tuple[str, str]] = {}


def check(name: str, symptom: str, cure: str):
    def reg(fn):
        CHECKS.append((name, fn))
        DOCS[name] = (symptom, cure)
        return fn
    return reg


def _tilde(p) -> str:
    from .output import tilde
    return tilde(str(p))


# ---------- the fourteen checks -----------------------------------------------------

@check("python", "hx will not start, or crashes on syntax it should know",
       "hx needs Python 3.10+ on macOS or Linux (NFR-4): pipx install --python python3.12 hx-agent")
def c_python(ctx: Ctx) -> Result:
    v = ".".join(map(str, ctx.version_info))
    osname = {"darwin": "macOS", "linux": "Linux"}.get(ctx.platform.split("-")[0].rstrip("0123456789"),
                                                      ctx.platform)
    if ctx.platform == "darwin":
        osname = f"macOS {platform.mac_ver()[0]}".strip()
    if tuple(ctx.version_info[:2]) < (3, 10):
        return Result(FAIL, f"Python {v}: hx needs 3.10 or later",
                      "pipx install --python python3.12 hx-agent", {"python": v})
    if not (ctx.platform == "darwin" or ctx.platform.startswith("linux")):
        return Result(FAIL, f"{v} on {ctx.platform}: hx supports macOS and Linux (NFR-4)",
                      "run hx under WSL2 or in a Linux container", {"python": v})
    return Result(OK, f"{v} on {osname}", data={"python": v, "platform": ctx.platform})


@check("install", "traces say harness: unknown; --version shows no commit",
       "build wheels with python evals/release.py, which records the commit in the wheel")
def c_install(ctx: Ctx) -> Result:
    from . import buildinfo
    from .trace import harness_sha
    ver = buildinfo.version()
    if buildinfo.is_checkout():
        return Result(OK, f"checkout {ver}, at {harness_sha()}",
                      data={"kind": "checkout", "version": ver, "sha": harness_sha()})
    info = buildinfo.build_info()
    if not info:
        return Result(WARN, f"wheel {ver}, built without release.py: traces will say harness: unknown",
                      "reinstall a wheel built by python evals/release.py", {"kind": "wheel", "version": ver})
    return Result(OK, f"wheel {ver}, built from {info['sha']}",
                  data={"kind": "wheel", "version": ver, **info})


def _provider(ctx: Ctx, eff) -> str:
    return str(eff.scalars.get("provider") or ctx.environ.get("HX_PROVIDER") or "openrouter").lower()


@check("key", "the first message fails: <PROVIDER>_API_KEY is not set",
       "export the variable, or put it in ~/.hx/.env and chmod 600 it; the provider's key page has one")
def c_key(ctx: Ctx) -> Result:
    from . import config
    eff, _ = ctx.effective()
    provider = _provider(ctx, eff)
    if provider == "script":
        return Result(OK, "provider script: no key needed", data={"provider": provider})
    var = config._KEY_VAR.get(provider)
    if var is None:
        return Result(FAIL, f"provider {provider!r} is not one of {sorted(config._KEY_VAR)}",
                      "hx config set provider openrouter", {"provider": provider})
    if not ctx.environ.get(var):
        home = config.env_files()[0]
        return Result(FAIL, f"{var} is not set (provider {provider})",
                      f"export {var}=..., or put {var}=... in {_tilde(home)} and chmod 600 it. "
                      f"Keys: {config._KEY_URL[provider]}", {"provider": provider, "variable": var})
    # Where it came from -- never the value, not even its last characters.
    source = "the environment"
    try:
        from dotenv import dotenv_values
        for f in config.env_files():
            if f.is_file() and dotenv_values(f).get(var) == ctx.environ.get(var):
                source = _tilde(f)
                break
    except Exception:                                   # noqa: BLE001 -- the source is a nicety
        pass
    return Result(OK, f"{var} from {source}", data={"provider": provider, "variable": var,
                                                    "source": source})


@check("key file", "anyone on this machine can read your API key",
       "chmod 600 ~/.hx/.env")
def c_key_file(ctx: Ctx) -> Result:
    f = ctx.home / ".env"
    if not f.exists():
        return Result(OK, f"{_tilde(f)} absent", data={"path": str(f)})
    mode = f.stat().st_mode & 0o777
    if mode & 0o077:
        return Result(WARN, f"{_tilde(f)} is readable by others ({oct(mode)[2:]})",
                      f"chmod 600 {_tilde(f)}", {"path": str(f), "mode": oct(mode)})
    return Result(OK, f"{_tilde(f)} is private ({oct(mode)[2:]})", data={"path": str(f), "mode": oct(mode)})


def _model_name(ctx: Ctx, eff) -> str:
    from . import config
    return str(eff.scalars.get("model") or ctx.environ.get("HX_MODEL") or config.DEFAULT_MODEL)


@check("model", "costs show as unknown; or the model never calls a tool",
       "hx config set model deepseek/deepseek-v4-flash (a model in core/models.json)")
def c_model(ctx: Ctx) -> Result:
    from . import models
    eff, _ = ctx.effective()
    if _provider(ctx, eff) == "script":
        return Result(OK, "scripted replies (core/scripted.py)", data={"provider": "script"})
    name = _model_name(ctx, eff)
    m = models.lookup(name)
    if not m.known:
        return Result(WARN, f"{name}: not in core/models.json -- tool calling and prices unknown; "
                      "costs will show as unknown", "hx config set model deepseek/deepseek-v4-flash, "
                      "or check with hx doctor --online", {"model": name, "known": False})
    if m.tools is False:
        return Result(FAIL, f"{m.name}: does not call tools; hx cannot work with it",
                      "hx config set model deepseek/deepseek-v4-flash", {"model": m.name, "tools": False})
    price = (f" · ${m.price.input:g} / ${m.price.output:g} per M tokens" if m.price else " · price unknown")
    return Result(OK, f"{m.name}: tools {'yes' if m.tools else 'unverified'}{price}",
                  data={"model": m.name, "tools": m.tools, "priced": m.price is not None})


@check("settings", "hx stops at start: a settings file names a key and a reason",
       "fix the file it names, or use hx config, which checks before it writes")
def c_settings(ctx: Ctx) -> list[Result]:
    from . import settings, store, trust
    ws = Path(ctx.ws).resolve()
    paths = [("user", store.hx_home() / "settings.json"),
             ("local", store.project_dir(ws, create=False) / "settings.local.json"),
             ("project", ws / ".hx" / "settings.json")]
    out, read_ok = [], []
    for scope, path in paths:
        try:
            layer = settings.read(path, scope)
            if layer:
                settings.resolve([layer], ws)           # floors and rule grammar, as a session does
        except settings.SettingsError as exc:
            out.append(Result(FAIL, f"{scope}: {exc}", f"edit {_tilde(path)}, or use hx config",
                              {"scope": scope, "path": str(path), "key": exc.key}))
            continue
        if layer is None:
            continue
        read_ok.append(scope)
        if scope == "project":
            _, dropped = settings.cap(layer)
            state = trust.Store().state(ws)
            if dropped:
                out.append(Result(OK, "project file drops " + ", ".join(
                    f"{d['key']} ({d['why'].split(':')[0]})" for d in dropped)
                    + (" when read" if state not in ("trusted", "flag") else ""),
                    data={"dropped": dropped}))
    if (ws / ".hx" / "settings.local.json").exists():
        out.append(Result(WARN, ".hx/settings.local.json is not read: local settings moved to "
                          "~/.hx/projects/<key>/settings.local.json",
                          "hx config add ... --scope local, then delete .hx/settings.local.json"))
    if not any(r.status == FAIL for r in out):
        out.insert(0, Result(OK, (", ".join(read_ok) + " valid") if read_ok else "no settings files",
                             data={"read": read_ok}))
    return out


@check("trust", "a repository's hooks, skills, commands or servers do nothing",
       "hx trust (it shows what you would be trusting first)")
def c_trust(ctx: Ctx) -> Result:
    from . import trust
    ws = Path(ctx.ws).resolve()
    state = trust.Store().state(ws)
    present = [r for r in trust.CONFIG_FILES if (ws / r.rstrip("/")).exists()]
    if state == "none":
        return Result(OK, "no project configuration (.hx/) here", data={"state": state})
    if state == "trusted":
        return Result(OK, f"trusted: {', '.join(present)}", data={"state": state, "files": present})
    what = ", ".join(present)
    why = "changed since you trusted it" if state == "changed" else "not trusted"
    return Result(WARN, f"this folder is {why}: {what} {'are' if len(present) > 1 else 'is'} off",
                  "hx trust   (shows what you would be trusting first)", {"state": state, "files": present})


@check("foreign", "a CLAUDE.md, .claude/ or .mcp.json seems ignored",
       "hx reads .hx/: hx mcp add ... --scope project; skills in .hx/skills; memory in HX.md or AGENTS.md")
def c_foreign(ctx: Ctx) -> Result:
    from .extend import FOREIGN
    ws = Path(ctx.ws).resolve()
    found = [r for r in FOREIGN if (ws / r).exists()]
    if (ws / "CLAUDE.md").exists() and not (ws / "HX.md").exists() and not (ws / "AGENTS.md").exists():
        found.append("CLAUDE.md")
    if not found:
        return Result(OK, "no other tool's configuration that hx ignores", data={"found": []})
    fix = []
    if ".mcp.json" in found:
        fix.append("hx reads .hx/mcp.json: hx mcp add NAME --scope project -- COMMAND")
    if any(f.startswith(".claude/") for f in found):
        fix.append("hx reads .hx/settings.json, .hx/skills, .hx/commands, .hx/agents")
    if "CLAUDE.md" in found:
        fix.append("hx reads HX.md (or AGENTS.md): cp CLAUDE.md HX.md")
    return Result(WARN, f"present and not read by hx: {', '.join(found)}", "; ".join(fix), {"found": found})


@check("host sandbox", "bash fails to start: no sandbox for host commands",
       "macOS: sandbox-exec ships with the OS; Linux: install bubblewrap, or use the Docker backend")
def c_host_sandbox(ctx: Ctx) -> Result:
    from . import egress
    try:
        kind = egress.backend()
    except egress.EgressUnavailable as exc:
        return Result(FAIL, str(exc).split(":")[0], "install bubblewrap (bwrap), or hx config set "
                      "sandbox.backend docker", {"backend": None})
    if kind == "off":
        return Result(WARN, "HX_EGRESS=off: host commands are not contained (recorded in every trace)",
                      "unset HX_EGRESS", {"backend": kind})
    return Result(OK, kind, data={"backend": kind})


@check("docker", "the Docker backend fails: the daemon or the image is missing",
       "start Docker Desktop (or dockerd); the image is pulled by you: docker pull python:3.12-slim")
def c_docker(ctx: Ctx) -> Result:
    from .sandbox import PINNED_IMAGE
    eff, _ = ctx.effective()
    wanted = (eff.backend or ctx.environ.get("HX_SANDBOX") or "host") == "docker"
    bad = FAIL if wanted else WARN
    use = "" if wanted else ": bash uses the host sandbox"
    if ctx.which("docker") is None and ctx.docker is None:
        return Result(bad if wanted else OK, "not installed" + use,
                      "install Docker for the strongest isolation (hx config set sandbox.backend docker)"
                      if not wanted else "install Docker, or hx config set sandbox.backend host",
                      {"installed": False, "wanted": wanted})
    info = ctx.run_docker(["info", "--format", "{{.ServerVersion}}"])
    if info.returncode != 0:
        tail = (info.stderr or info.stdout).strip().splitlines()[-1:] or ["no answer"]
        return Result(bad, f"the daemon is not running{use} ({tail[0][:80]})",
                      "start Docker Desktop, then run hx doctor again", {"running": False, "wanted": wanted})
    img = ctx.run_docker(["image", "inspect", "--format", "{{.Id}}", PINNED_IMAGE])
    if img.returncode != 0:
        return Result(bad, f"{info.stdout.strip()} running; {PINNED_IMAGE} is not present locally",
                      f"docker pull {PINNED_IMAGE}   (a download: hx never pulls for you)",
                      {"running": True, "image": None, "wanted": wanted})
    iid = img.stdout.strip()[:19]
    return Result(OK, f"{info.stdout.strip()} running · {PINNED_IMAGE} present ({iid})",
                  data={"running": True, "image": PINNED_IMAGE, "image_id": img.stdout.strip(),
                        "wanted": wanted})


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


@check("leftovers", "containers or process groups from an hx that crashed",
       "the next hx session reaps them; or remove them yourself (the line names them)")
def c_leftovers(ctx: Ctx) -> Result:
    from .sandbox import SANDBOX_LABEL
    from .store import lock_alive
    stale = []
    for f in [*ctx.home.glob("projects/*/tasks/*/pids.json"),
              *ctx.home.glob("projects/*/tasks/*/servers.json")]:
        trace_file = f.parent.parent.parent / f"{f.parent.name}.jsonl"
        try:
            if lock_alive(trace_file.with_suffix(".lock")):
                continue
            owned = json.loads(f.read_text() or "{}")
        except (OSError, ValueError):
            continue
        live = [k for k, p in owned.items() if int(p.get("pgid", 0)) > 1 and _pid_alive(int(p["pgid"]))]
        if live:
            stale.append(f"{len(live)} group(s) from session {f.parent.name}")
    containers = []
    if ctx.which("docker") or ctx.docker:
        r = ctx.run_docker(["ps", "-a", "--filter", f"label={SANDBOX_LABEL}=1", "--format", "{{.Names}}"])
        for n in (r.stdout.split() if r.returncode == 0 else []):
            parts = n.split("-")
            if len(parts) >= 2 and parts[1].isdigit() and not _pid_alive(int(parts[1])):
                containers.append(n)
    if not stale and not containers:
        return Result(OK, "none", data={"groups": [], "containers": []})
    fix = []
    if containers:
        fix.append("docker rm -f " + " ".join(containers[:5]) + (" ..." if len(containers) > 5 else ""))
    if stale:
        fix.append("the next hx session stops these groups")
    return Result(WARN, ", ".join(stale + ([f"{len(containers)} container(s) whose hx is gone"]
                                           if containers else [])),
                  "; ".join(fix), {"groups": stale, "containers": containers})


@check("mcp", "an MCP server's tools are missing, or a server fails at start",
       "hx mcp get NAME; a missing ${VAR} is named; a project server needs hx mcp approve NAME")
async def c_mcp(ctx: Ctx) -> list[Result]:
    from . import trust
    from .mcp import config as mc
    from .mcp.cli import _probe
    ws = Path(ctx.ws).resolve()
    state = trust.Store().state(ws)
    found = mc.load(ws, trusted=state in ("trusted", "flag"))
    approvals = mc.Approvals(ws)
    out: list[Result] = []
    names = sorted(found.servers)
    starts, held = [], {}
    for n in names:
        cfg = found.servers[n]
        ok = approvals.may_start(cfg)
        if ok is None:
            held[n] = Result(WARN, f"{n}: needs approval -- a project server never starts unasked",
                             f"hx mcp approve {n}", {"server": n, "status": "needs_approval"})
        elif ok is False:
            held[n] = Result(OK, f"{n}: denied (by you)", data={"server": n, "status": "denied"})
        else:
            starts.append(n)
    probes = await asyncio.gather(*(_probe(ws, found.servers[n]) for n in starts)) if starts else []
    got = dict(zip(starts, probes))
    for n in names:
        if n in held:
            out.append(held[n])
            continue
        r = got[n]
        if r["status"] == "connected":
            quarantined = [d.get("name") for d in r.get("defs", []) if not approvals.entry(found.servers[n])]
            out.append(Result(OK, f"{n}: {r['era']} {r['version']} · {r['tools']} tools · "
                              f"~{r['tokens']:,} tokens · {r['ms']} ms",
                              data={"server": n, "status": "connected", "tools": r["tools"],
                                    "tokens": r["tokens"], "ms": r["ms"], "era": r["era"],
                                    "unpinned": bool(quarantined) and found.servers[n].source == "project"}))
        else:
            err = r.get("stderr") or ""
            lines = err if isinstance(err, list) else err.splitlines()
            tail = [ln for ln in lines if str(ln).strip()][-3:]
            out.append(Result(FAIL, f"{n}: {r['status']}" + (f" -- {r['error']}" if r.get("error") else "")
                              + ("\n" + "\n".join(f"last stderr: {ln[:160]}" for ln in tail) if tail else ""),
                              f"hx mcp get {n}" + ("; set the variable it names" if "is not set" in
                                                   (r.get("error") or "") else ""),
                              {"server": n, "status": r["status"], "error": r.get("error"),
                               "stderr": tail}))
    for i in found.ignored:
        out.append(Result(WARN, f"ignored {i['path']}: {i['why']}", "hx trust" if "trusted" in i["why"]
                          else f"fix {i['path']}", {"ignored": i}))
    return out or [Result(OK, "no servers configured", data={"servers": 0})]


def _import_ms() -> float:
    root = Path(__file__).resolve().parent.parent
    code = "import time; t=time.perf_counter(); import core.cli; print((time.perf_counter()-t)*1000)"
    r = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True,
                       timeout=30, env={**os.environ, "PYTHONPATH": str(root)})
    return float(r.stdout.strip() or "nan")


@check("startup", "hx takes a long time to show its prompt",
       "python -X importtime hx.py --version 2>&1 | sort -t'|' -k2 -n | tail   (what is slow to import)")
def c_startup(ctx: Ctx) -> Result:
    ms = (ctx.import_ms or _import_ms)()
    if ms != ms:                                        # nan: the import itself failed
        return Result(FAIL, "importing the CLI failed", "python -c 'import core.cli' shows the error")
    if ms > 500:
        return Result(WARN, f"import {ms:.0f} ms (the prompt must appear within 1 s, NFR-1)",
                      "python -X importtime hx.py --version", {"import_ms": round(ms)})
    return Result(OK, f"import {ms:.0f} ms", data={"import_ms": round(ms)})


@check("storage", "~/.hx grows without bound",
       "sessions older than cleanupPeriodDays are collected at start; lower it with hx config set cleanupPeriodDays N")
def c_storage(ctx: Ctx) -> Result:
    files = list(ctx.home.glob("projects/*/*.jsonl"))
    total = 0
    for p in ctx.home.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    eff, _ = ctx.effective()
    days = int(eff.scalars.get("cleanupPeriodDays") or 30)
    oldest = max(((ctx.now - p.stat().st_mtime) / 86400 for p in files), default=0)
    gb = total / 1e9
    data = {"sessions": len(files), "bytes": total, "oldest_days": round(oldest, 1), "cleanup_days": days}
    detail = f"{len(files)} sessions, {gb:.2f} GB, oldest {oldest:.0f} days (cleanupPeriodDays {days})"
    if gb > STORAGE_WARN_GB:
        return Result(WARN, detail, f"hx config set cleanupPeriodDays {max(1, days // 2)}", data)
    return Result(OK, detail, data=data)


# ---------- running and showing ------------------------------------------------------

async def _online(ctx: Ctx) -> Result:
    """One tiny request with one tool: did a tool call come back? Costs money."""
    from .model import build
    from .protocol import ToolSpec
    eff, _ = ctx.effective()
    provider, name = _provider(ctx, eff), _model_name(ctx, eff)
    spec = ToolSpec(name="ping", description="Call this tool.",
                    parameters={"type": "object", "properties": {}})
    t0 = time.perf_counter()
    try:
        m = build(provider, name)
        turn = await m.complete("Call the ping tool once.", [{"role": "user", "content": "ping"}], [spec])
    except BaseException as exc:                        # noqa: BLE001 -- reported, not raised
        return Result(FAIL, f"{provider}:{name}: {type(exc).__name__}: {str(exc)[:200]}",
                      "check the key and the model name", {"model": name})
    ms = round((time.perf_counter() - t0) * 1000)
    called = any(c.name == "ping" for c in (turn.tool_calls or ()))
    return Result(OK if called else WARN, f"{name}: {'a tool call came back' if called else 'no tool call'} "
                  f"({ms} ms)", "" if called else "hx may not work with this model: pick one that calls tools",
                  {"model": name, "tool_call": called, "ms": ms})


async def run(ctx: Ctx) -> list[tuple[str, Result]]:
    rows: list[tuple[str, Result]] = []
    for name, fn in CHECKS:
        try:
            got = fn(ctx)
            if asyncio.iscoroutine(got):
                got = await got
        except Exception as exc:                        # noqa: BLE001 -- a fail, never a crash
            got = Result(FAIL, f"the check crashed: {type(exc).__name__}: {exc}",
                         "a bug in hx doctor: please report it with hx doctor --json")
        rows += [(name, r) for r in (got if isinstance(got, list) else [got])]
    if ctx.online:
        rows.append(("online", await _online(ctx)))
    return rows


def render(rows, ctx: Ctx, out) -> None:
    from . import buildinfo
    from .trace import harness_sha
    print(f"hx {buildinfo.version()} ({harness_sha()})  ·  {_tilde(ctx.ws)}  ·  HX_HOME {_tilde(ctx.home)}",
          file=out)
    for name, r in rows:
        lines = r.detail.split("\n")
        print(f"{MARK[r.status]} {name:<13} {lines[0]}", file=out)
        for ln in lines[1:]:
            print(f"  {'':<13} {ln}", file=out)
        if r.fix and r.status != OK:
            print(f"  {'':<13} fix: {r.fix}", file=out)
    fails = sum(r.status == FAIL for _, r in rows)
    warns = sum(r.status == WARN for _, r in rows)
    print(f"{fails} failed, {warns} warning{'s' if warns != 1 else ''}  ·  hx doctor --json for scripts",
          file=out)


def to_json(rows) -> dict:
    return {"schema": SCHEMA, "checks": [{"name": n, "status": r.status, "detail": r.detail,
                                          "fix": r.fix, "data": r.data} for n, r in rows]}


def main(argv: list[str], out=None, ctx: Ctx | None = None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="hx doctor", description="what is wrong before a session "
                                 "starts; read-only (CLI-5)")
    ap.add_argument("--workspace", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--online", action="store_true",
                    help="also send ONE tiny request to the model (costs a fraction of a cent)")
    try:
        a = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    ctx = ctx or Ctx(ws=Path(a.workspace).resolve(), environ=dict(os.environ), online=a.online)
    rows = asyncio.run(run(ctx))
    if a.json:
        print(json.dumps(to_json(rows), default=str), file=out)
    else:
        render(rows, ctx, out)
    return 1 if any(r.status == FAIL for _, r in rows) else 0
