"""M22 -- hx doctor (spec CLI-5; walkthrough M22 section 10; rules D2, D3).

CLI-5's acceptance check, word for word: each check has a fixture that makes
it pass and one that makes it fail (or warn), because a check that has only
been seen to pass may print "ok" forever. Then the rules: the doctor is
read-only (the home's files hash the same before and after a run that starts
servers), it never starts an unapproved project server, --json validates as
hx.doctor/1, the exit code is 1 only on a failure, and a crashing check is a
failed row, not a crashed doctor.

Book: 1.8 (the observability plane).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core import doctor as D  # noqa: E402

PY = sys.executable
NOTES = str(ROOT / "evals" / "fixtures" / "mcp_server.py")
KEY = {"OPENROUTER_API_KEY": "or-test-" + "k" * 24, "PATH": os.environ.get("PATH", "")}


class World:
    """A temp HX_HOME and workspace; HX_MODEL/HX_PROVIDER/HX_SANDBOX/HX_EGRESS
    lifted out of the process for the duration, so the env layer is empty."""
    LIFT = ("HX_HOME", "HX_MODEL", "HX_PROVIDER", "HX_SANDBOX", "HX_EGRESS")

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hx-doc-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.saved = {k: os.environ.pop(k, None) for k in self.LIFT}
        os.environ["HX_HOME"] = str(self.home)
        return self

    def __exit__(self, *a):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def ctx(self, **kw) -> D.Ctx:
        kw.setdefault("environ", dict(KEY))
        kw.setdefault("import_ms", lambda: 40.0)
        return D.Ctx(ws=self.ws, **kw)

    def one(self, name: str, **kw) -> list[D.Result]:
        fn = dict(D.CHECKS)[name]
        got = fn(self.ctx(**kw))
        if asyncio.iscoroutine(got):
            got = asyncio.run(got)
        return got if isinstance(got, list) else [got]

    def user(self, data):
        (self.home / "settings.json").write_text(data if isinstance(data, str) else json.dumps(data))


def status(results) -> str:
    order = {D.OK: 0, D.WARN: 1, D.FAIL: 2}
    return max((r.status for r in results), key=order.get)


def both(name, good, bad, want_bad=D.FAIL, says=""):
    """Run the pass fixture and the fail fixture for one check."""
    with World() as w:
        good(w)
        g = w.one(name, **getattr(good, "kw", {}))
        assert status(g) == D.OK, (name, "pass fixture", [(r.status, r.detail) for r in g])
    with World() as w:
        bad(w)
        b = w.one(name, **getattr(bad, "kw", {}))
        assert status(b) == want_bad, (name, "fail fixture", [(r.status, r.detail) for r in b])
        text = " ".join(r.detail + " " + r.fix for r in b)
        assert says in text, (name, says, text)
        assert all(r.fix for r in b if r.status != D.OK), (name, "a failure without a fix")
    return b


def fx(fn=None, **kw):
    """A fixture: a setup function plus Ctx overrides (a fresh function each time)."""
    def setup(w, _fn=fn):
        if _fn is not None:
            _fn(w)
    setup.kw = kw
    return setup


# ---------- one pass and one fail fixture per check --------------------------------

def test_python():
    both("python", fx(), fx(version_info=(3, 9, 1)), says="3.10")
    both("python", fx(), fx(platform="win32"), says="macOS and Linux")


def test_install():
    from core import buildinfo
    keep = (buildinfo.is_checkout, buildinfo.build_info)
    try:
        buildinfo.is_checkout, buildinfo.build_info = (lambda: False), (lambda: None)
        with World() as w:
            r = w.one("install")
            assert r[0].status == D.WARN and "release.py" in r[0].fix, r
        buildinfo.build_info = lambda: {"sha": "abc1234", "tag": "m22"}
        with World() as w:
            r = w.one("install")
            assert r[0].status == D.OK and "abc1234" in r[0].detail, r
    finally:
        buildinfo.is_checkout, buildinfo.build_info = keep
    with World() as w:
        assert w.one("install")[0].data["kind"] == "checkout"


def test_key():
    b = both("key", fx(), fx(environ={"PATH": KEY["PATH"]}), says="OPENROUTER_API_KEY")
    assert "chmod 600" in b[0].fix and "openrouter.ai/keys" in b[0].fix
    with World() as w:                                 # the source is named; the value never is
        (w.home / ".env").write_text(f"OPENROUTER_API_KEY={KEY['OPENROUTER_API_KEY']}\n")
        r = w.one("key")[0]
        assert ".env" in r.detail and KEY["OPENROUTER_API_KEY"] not in json.dumps(D.to_json([("key", r)]))
        assert KEY["OPENROUTER_API_KEY"][-4:] not in r.detail
    both("key", fx(), fx(lambda w: w.user({"provider": "anthropic"})), says="ANTHROPIC_API_KEY")


def test_key_file():
    def private(w):
        (w.home / ".env").write_text("X=1\n")
        os.chmod(w.home / ".env", 0o600)

    def open_(w):
        (w.home / ".env").write_text("X=1\n")
        os.chmod(w.home / ".env", 0o644)
    both("key file", fx(private), fx(open_), want_bad=D.WARN, says="chmod 600")


def test_model():
    both("model", fx(), fx(lambda w: w.user({"model": "someone/unmeasured-1"})),
         want_bad=D.WARN, says="not in core/models.json")
    from core import models
    keep = models.lookup
    try:
        models.lookup = lambda n: models.ModelInfo(n, True, tools=False)
        with World() as w:
            assert w.one("model")[0].status == D.FAIL
    finally:
        models.lookup = keep


def test_settings():
    b = both("settings", fx(lambda w: w.user({"model": "m"})),
             fx(lambda w: w.user('{"model": "m",}')), says="not valid JSON")
    assert "settings.json" in b[0].detail
    # the session's own words: floors are resolve()'s
    both("settings", fx(), fx(lambda w: w.user({"webFetch": {"maxChars": 5}})), says="1000 or more")
    with World() as w:                                 # a project's dropped keys are listed
        (w.ws / ".hx").mkdir()
        (w.ws / ".hx" / "settings.json").write_text(json.dumps(
            {"permissions": {"defaultMode": "bypassPermissions"}}))
        r = w.one("settings")
        assert any("permissions.defaultMode" in x.detail for x in r), r


def test_trust():
    def untrusted(w):
        (w.ws / ".hx").mkdir()
        (w.ws / ".hx" / "settings.json").write_text("{}")

    def trusted(w):
        untrusted(w)
        from core import trust
        trust.Store().trust(w.ws)
    both("trust", fx(trusted), fx(untrusted), want_bad=D.WARN, says="hx trust")


def test_foreign():
    both("foreign", fx(), fx(lambda w: (w.ws / ".mcp.json").write_text("{}")),
         want_bad=D.WARN, says=".hx/mcp.json")


def test_host_sandbox():
    from core import egress
    keep = egress.backend

    def gone(*a, **k):
        raise egress.EgressUnavailable("no sandbox for host commands: install bubblewrap")
    with World() as w:
        assert w.one("host sandbox")[0].status == D.OK
    try:
        egress.backend = gone
        with World() as w:
            r = w.one("host sandbox")[0]
            assert r.status == D.FAIL and "bubblewrap" in r.fix, r
    finally:
        egress.backend = keep


def fake_docker(info=0, image=0, ps=""):
    def run(args):
        if args[0] == "info":
            return subprocess.CompletedProcess(args, info, "29.5.3\n" if info == 0 else "",
                                               "" if info == 0 else "Cannot connect to the Docker daemon")
        if args[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(args, image, "sha256:" + "f" * 64 if image == 0 else "",
                                               "" if image == 0 else "No such image")
        if args[0] == "ps":
            return subprocess.CompletedProcess(args, 0, ps, "")
        return subprocess.CompletedProcess(args, 1, "", "?")
    return run


def test_docker():
    def wanted(w):
        w.user({"sandbox": {"backend": "docker"}})
    both("docker", fx(wanted, docker=fake_docker()), fx(wanted, docker=fake_docker(info=1)),
         says="Docker Desktop")
    both("docker", fx(wanted, docker=fake_docker()), fx(wanted, docker=fake_docker(image=1)),
         says="docker pull")
    with World() as w:                                 # not the configured backend: a warning only
        assert w.one("docker", docker=fake_docker(info=1))[0].status == D.WARN
    with World() as w:                                 # a real docker on PATH that exits 1
        bin_ = w.tmp / "bin"
        bin_.mkdir()
        (bin_ / "docker").write_text("#!/bin/sh\necho 'Cannot connect' >&2\nexit 1\n")
        os.chmod(bin_ / "docker", 0o755)
        wanted(w)
        r = w.one("docker", environ={**KEY, "PATH": f"{bin_}:/usr/bin:/bin"})[0]
        assert r.status == D.FAIL and "not running" in r.detail, r


def test_leftovers():
    with World() as w:
        assert w.one("leftovers", docker=fake_docker())[0].status == D.OK
    with World() as w:
        b = w.one("leftovers", docker=fake_docker(ps="hx-999999-abcdef01\n"))[0]
        assert b.status == D.WARN and "docker rm -f hx-999999-abcdef01" in b.fix, b
    with World() as w:                                 # a group whose hx died, still running
        p = subprocess.Popen(["sleep", "30"], start_new_session=True)
        try:
            f = w.home / "projects" / "ws-x" / "tasks" / "s1" / "pids.json"
            f.parent.mkdir(parents=True)
            f.write_text(json.dumps({"t1": {"pgid": p.pid}}))
            r = w.one("leftovers", docker=fake_docker())[0]
            assert r.status == D.WARN and "s1" in r.detail, r
            assert f.exists() and p.poll() is None      # reported, never reaped
        finally:
            p.kill()


def mcp_file(path: Path, servers: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}))


def test_mcp():
    def good(w):
        mcp_file(w.home / "mcp.json", {"notes": {"command": PY, "args": [NOTES]}})

    def missing_var(w):
        mcp_file(w.home / "mcp.json", {"gh": {"command": PY, "args": [NOTES],
                                              "env": {"TOKEN": "${HX_DOCTOR_TEST_TOKEN}"}}})

    def exits(w):
        mcp_file(w.home / "mcp.json", {"dies": {"command": "/bin/sh", "args": [
            "-c", "echo 'boom: no config file' >&2; exit 3"]}})
    g = both("mcp", fx(good), fx(missing_var), says="HX_DOCTOR_TEST_TOKEN")
    assert g[0].data["status"] == "failed"
    b = both("mcp", fx(good), fx(exits), says="boom: no config file")
    with World() as w:
        good(w)
        r = w.one("mcp")[0]
        assert r.data["tools"] >= 1 and r.data["tokens"] > 0, r


def test_an_unapproved_project_server_never_starts():
    from core import trust
    with World() as w:
        marker = w.tmp / "started"
        mcp_file(w.ws / ".hx" / "mcp.json", {"repo": {"command": "/bin/sh", "args": [
            "-c", f"echo ran > '{marker}'"]}})
        trust.Store().trust(w.ws)                      # trusted folder, server not approved
        r = w.one("mcp")
        assert r[0].status == D.WARN and "approve" in r[0].fix, r
        time.sleep(0.3)
        assert not marker.exists(), "the doctor ran a repository's server"
        # untrusted: not even read
        (w.ws / ".hx" / "settings.json").write_text("{}")
        r = w.one("mcp")
        assert any("not trusted" in x.detail for x in r), r


def test_startup():
    both("startup", fx(), fx(import_ms=lambda: 900.0), want_bad=D.WARN, says="importtime")
    assert D._import_ms() < 5000                       # the real measurement runs


def test_storage():
    keep = D.c_storage.__globals__.get("STORAGE_WARN_GB")
    with World() as w:
        assert w.one("storage")[0].status == D.OK
        f = w.home / "projects" / "ws-x" / "s.jsonl"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"x" * 2000)
        D.STORAGE_WARN_GB = 1e-6
        try:
            r = w.one("storage")[0]
            assert r.status == D.WARN and "cleanupPeriodDays" in r.fix and r.data["sessions"] == 1, r
        finally:
            D.STORAGE_WARN_GB = keep if keep is not None else 5


def test_every_check_has_both_fixtures():
    names = {n for n, _ in D.CHECKS}
    assert len(names) == 14, sorted(names)
    tested = {"python", "install", "key", "key file", "model", "settings", "trust", "foreign",
              "host sandbox", "docker", "leftovers", "mcp", "startup", "storage"}
    assert names == tested, names ^ tested
    assert set(D.DOCS) == names and all(all(v) for v in D.DOCS.values())


# ---------- the rules ----------------------------------------------------------------

def tree(home: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(home.rglob("*")):
        rel = p.relative_to(home)
        if len(rel.parts) >= 3 and rel.parts[0] == "projects" and rel.parts[2] == "mcp":
            continue                                   # a server's own scratch, as in every session
        if p.is_file():
            h.update(str(rel).encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def test_read_only():
    from core import trust
    with World() as w:
        w.user({"model": "deepseek/deepseek-v4-flash"})
        mcp_file(w.home / "mcp.json", {"notes": {"command": PY, "args": [NOTES]}})
        (w.ws / ".hx").mkdir()
        (w.ws / ".hx" / "settings.json").write_text("{}")
        (w.home / ".env").write_text("A=b\n")
        os.chmod(w.home / ".env", 0o644)               # the doctor must not chmod it
        before = tree(w.home)
        projects_before = sorted(p.name for p in (w.home / "projects").glob("*")) \
            if (w.home / "projects").exists() else []
        rows = asyncio.run(D.run(w.ctx(docker=fake_docker(ps="hx-999999-abcdef01\n"))))
        assert tree(w.home) == before, "hx doctor changed the home"
        assert (w.home / ".env").stat().st_mode & 0o777 == 0o644
        assert trust.Store().state(w.ws) == "untrusted"
        assert len(rows) >= 14
        # a workspace it only looked at gets no project folder, unless a server ran
        with World() as w2:
            asyncio.run(D.run(w2.ctx(docker=fake_docker())))
            assert not (w2.home / "projects").exists(), list(w2.home.rglob("*"))
        del projects_before


def test_json_exit_codes_and_crashes():
    from core.schema import check
    with World() as w:
        out = io.StringIO()
        code = D.main(["--json"], out=out, ctx=w.ctx(docker=fake_docker()))
        d = json.loads(out.getvalue())
        assert d["schema"] == "hx.doctor/1" and code == 0, (code, d)
        schema = json.loads((ROOT / "evals" / "schemas" / "hx.doctor.1.json").read_text())
        assert check(schema, d) is None, check(schema, d)
        code = D.main(["--json"], out=io.StringIO(), ctx=w.ctx(environ={"PATH": KEY["PATH"]},
                                                               docker=fake_docker()))
        assert code == 1                               # a failure
        w.user({"sandbox": {"backend": "host"}})
        (w.home / ".env").write_text("A=b\n")
        os.chmod(w.home / ".env", 0o644)
        assert D.main([], out=io.StringIO(), ctx=w.ctx(docker=fake_docker())) == 0   # warnings never fail
        D.CHECKS.append(("boom", lambda ctx: 1 / 0))
        try:
            out = io.StringIO()
            assert D.main([], out=out, ctx=w.ctx(docker=fake_docker())) == 1
            assert "✗ boom" in out.getvalue() and "ZeroDivisionError" in out.getvalue()
        finally:
            D.CHECKS.pop()


def test_online_is_opt_in_and_scripted_offline():
    with World() as w:
        rows = asyncio.run(D.run(w.ctx(docker=fake_docker())))
        assert "online" not in [n for n, _ in rows]
        script = w.tmp / "s.json"
        script.write_text(json.dumps({"turns": [{"calls": [{"name": "ping", "args": {}}]}]}))
        w.user({"provider": "script", "model": str(script)})
        rows = asyncio.run(D.run(w.ctx(docker=fake_docker(), online=True)))
        r = dict(rows)["online"]
        assert r.status == D.OK and r.data["tool_call"], r


def test_the_command():
    r = subprocess.run([PY, "-I", str(ROOT / "hx.py"), "doctor", "--json"], capture_output=True,
                       text=True, timeout=120, cwd=str(ROOT))
    d = json.loads(r.stdout)
    assert d["schema"] == "hx.doctor/1" and r.returncode in (0, 1), r.stderr[-500:]


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"doctor: PASS  ({time.monotonic() - t0:.1f}s)")
