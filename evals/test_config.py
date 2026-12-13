"""M22 -- hx config and /config (spec CFG-4; walkthrough M22 section 09; rules D2, D4).

CFG-4's round trip, for every scope and every kind of key: set, then get names
that scope as the origin, then the file holds exactly the change, then the
layers every front end resolves (core/profile.permissions_for, PR-1) carry the
value, then unset restores the earlier value and origin. One key goes all the
way through a real `hx -p` and changes what the session does. Then the
refusals, each in the session's own words: a bad type, a value under its
floor, a privilege key in the project scope, a secret, an unknown key -- and
two concurrent writers that must both land, and an agent that cannot reach
the files at all.

Book: 1.7 (the policy engine).
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core import config_cli as cc  # noqa: E402
from core import settings  # noqa: E402
from core.profile import Profile, permissions_for  # noqa: E402


class Home:
    """A temp HX_HOME and workspace, set for the duration."""

    def __enter__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hx-cfg-"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.saved = os.environ.get("HX_HOME")
        os.environ["HX_HOME"] = str(self.tmp / "home")
        return self

    def __exit__(self, *a):
        if self.saved is None:
            os.environ.pop("HX_HOME", None)
        else:
            os.environ["HX_HOME"] = self.saved

    def eff(self):
        # trust_flag: the project layer is read, as after `hx trust`
        perms, _ = permissions_for(Profile(trust_flag=True), self.ws)
        return perms.eff


def refused(fn, *args, says: str):
    try:
        fn(*args)
    except cc.Refused as exc:
        assert says in str(exc), (says, str(exc))
        return str(exc)
    raise AssertionError(f"not refused: {fn.__name__}{args}")


KINDS = [  # key, value as typed, value as stored, how the session exposes it
    ("model", "deepseek/deepseek-v4-flash", "deepseek/deepseek-v4-flash", lambda e: e.scalars.get("model")),
    ("cleanupPeriodDays", "14", 14, lambda e: e.scalars.get("cleanupPeriodDays")),
    ("webFetch.maxChars", "5000", 5000, lambda e: e.scalars.get("webFetch.maxChars")),
    ("limits.mcpOutputChars", "20000", 20000, lambda e: e.scalars.get("limits.mcpOutputChars")),
    ("permissions.defaultMode", "plan", "plan", lambda e: e.mode),
]


def test_the_round_trip_for_every_scope_and_kind():
    env_model = os.environ.pop("HX_MODEL", None)          # the env layer outranks every file
    try:
        for scope in cc.SCOPES:
            for key, typed, stored, seen in KINDS:
                with Home() as h:
                    before = seen(h.eff())
                    path = cc.set_key(h.ws, scope, key, typed)
                    on_disk = json.loads(path.read_text())
                    want: dict = {}
                    cc._put(want, key.split("."), stored)
                    assert on_disk == want, (scope, key, on_disk)          # exactly the change
                    assert seen(h.eff()) == stored, (scope, key, seen(h.eff()))
                    # the origin: in that file alone, and -- for the person's own files,
                    # which need no trust -- in the effective listing too
                    for only in ([scope] if scope == "project" else [scope, None]):
                        got = [r for r in cc.rows(h.ws, only) if r["key"] == key]
                        assert got and got[0]["value"] == stored and got[0]["scope"] == scope, \
                            (scope, key, only, got)
                    path2, was = cc.unset_key(h.ws, scope, key)
                    assert was and json.loads(path2.read_text()) == {}, (scope, key)
                    assert seen(h.eff()) == before, (scope, key, before, seen(h.eff()))
                    assert not [r for r in cc.rows(h.ws) if r["key"] == key and r["scope"] == scope]
    finally:
        if env_model is not None:
            os.environ["HX_MODEL"] = env_model


def test_lists_add_and_remove_one_entry():
    with Home() as h:
        for scope in ("user", "local", "project"):
            cc.add_value(h.ws, scope, "permissions.allow", f"bash(make {scope} *)")
        cc.add_value(h.ws, "local", "permissions.allow", "bash(make local *)")    # no duplicate
        rules = [(r.raw, r.source) for r in h.eff().rules["allow"]]
        for scope in ("user", "local", "project"):
            assert (f"bash(make {scope} *)", scope) in rules, rules
        assert sum(1 for r, _ in rules if r == "bash(make local *)") == 1
        _, was = cc.remove_value(h.ws, "local", "permissions.allow", "bash(make local *)")
        assert was and ("bash(make local *)", "local") not in [(r.raw, r.source) for r in h.eff().rules["allow"]]
        assert json.loads(cc.scope_path("local", h.ws).read_text()) == {}         # empty objects pruned
        cc.add_value(h.ws, "user", "sandbox.egressAllow", "pypi.org:443")
        assert "pypi.org:443" in h.eff().egress_allow


def test_the_refusals_speak_as_the_session_does():
    with Home() as h:
        # a bad type: the schema's own message, naming the file and key
        msg = refused(cc.set_key, h.ws, "user", "maxToolRounds", '"ten"', says="maxToolRounds")
        # ...which is exactly what a session would have printed for that file
        bad = h.tmp / "bad.json"
        bad.write_text(json.dumps({"maxToolRounds": "ten"}))
        try:
            settings.read(bad, "user")
        except settings.SettingsError as exc:
            assert str(exc).split(": ", 1)[1] == msg.split(": ", 1)[1], (str(exc), msg)
        refused(cc.set_key, h.ws, "user", "webFetch.maxChars", "500", says="must be 1000 or more")
        refused(cc.set_key, h.ws, "user", "permissions.defaultMode", "yolo", says="defaultMode")
        refused(cc.add_value, h.ws, "user", "permissions.allow", "bash(", says="permissions.allow")
        # privilege in the project scope: cap()'s own list, and the scope that can hold it
        for key, val in (("permissions.defaultMode", "bypassPermissions"),
                         ("permissions.defaultMode", "acceptEdits")):
            refused(cc.set_key, h.ws, "project", key, val, says="--scope local")
        refused(cc.add_value, h.ws, "project", "permissions.allow", "bash", says="TRU-2")
        refused(cc.add_value, h.ws, "project", "permissions.allow", "web_fetch(domain:x.com)", says="TRU-2")
        refused(cc.add_value, h.ws, "project", "sandbox.egressAllow", "x.com:443", says="TRU-2")
        refused(cc.add_value, h.ws, "project", "permissions.additionalDirectories", "/", says="TRU-2")
        assert not (h.ws / ".hx" / "settings.json").exists()        # nothing was written
        cc.set_key(h.ws, "local", "permissions.defaultMode", "acceptEdits")   # where it can live
        # secrets, by shape
        refused(cc.set_key, h.ws, "user", "model", "sk-or-v1-" + "a" * 40, says="secret")
        refused(cc.add_value, h.ws, "user", "permissions.allow", "bash(curl -H ghp_" + "b" * 30 + ")",
                says="secret")
        # unknown keys, with the nearest name; hooks and later keys explained
        refused(cc.set_key, h.ws, "user", "modle", "x", says="did you mean model")
        refused(cc.set_key, h.ws, "user", "hooks", "{}", says="edit the file")
        refused(cc.set_key, h.ws, "user", "permissions.allow", "bash(x)", says="is a list")
        refused(cc.add_value, h.ws, "user", "model", "x", says="not a list")
        # a broken file is never overwritten blind
        p = cc.scope_path("user", h.ws)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{ not json")
        refused(cc.set_key, h.ws, "user", "model", "m", says="fix it by hand")
        assert p.read_text() == "{ not json"


def test_the_cli_exit_codes_and_json():
    with Home() as h:
        def hx(*a):
            return subprocess.run([sys.executable, "-I", str(ROOT / "hx.py"), "config", *a,
                                   "--workspace", str(h.ws)], capture_output=True, text=True,
                                  env={**os.environ}, timeout=60)
        r = hx("set", "limits.mcpOutputChars", "30000")
        assert r.returncode == 0 and "settings.json" in r.stdout, r.stderr
        r = hx("get", "limits.mcpOutputChars", "--json")
        d = json.loads(r.stdout)
        assert d["schema"] == "hx.config/1" and d["values"][0]["value"] == 30000
        assert d["values"][0]["scope"] == "user"
        assert hx("set", "webFetch.maxChars", "5").returncode == 1
        assert hx("set", "model").returncode == 2                     # usage
        assert hx("frobnicate").returncode == 2
        r = hx("set", "--scope", "project", "model", "m")
        assert r.returncode == 0 and "trust this folder again" in r.stdout


def test_a_setting_changes_what_a_real_session_does():
    """End to end: maxToolRounds written by hx config stops a real hx -p."""
    from bed import Bed
    bed = Bed(files={"a.txt": "a\n"}, script=[{"calls": [{"name": "list_dir", "args": {}}]}])
    saved = os.environ.get("HX_HOME")
    os.environ["HX_HOME"] = str(bed.home)
    try:
        cc.set_key(bed.ws, "user", "maxToolRounds", "2")
    finally:
        if saved is None:
            os.environ.pop("HX_HOME", None)
        else:
            os.environ["HX_HOME"] = saved
    bed.extra_env["HX_MAX_ROUNDS"] = ""
    r = bed.run("-p", "list forever", "--output-format", "json")
    assert r.result and r.result.get("num_turns") == 2, (r.code, r.result, r.stderr[-500:])
    assert r.result.get("stop_reason") == "max_turns" or r.result.get("subtype") == "error_max_turns", r.result



def test_the_context_budget_setting_reaches_the_session():
    """docs/config.md promises contextBudget; the live run (L14) found it
    accepted and never read: the budget stayed at HX_CONTEXT_BUDGET's default.
    A settings file and --settings both set it now, below the model's window."""
    from bed import Bed
    from core.trace import read
    bed = Bed(files={"a.txt": "a\n"}, script=[{"text": "ok"}, {"text": "ok"}])
    bed.extra_env["HX_CONTEXT_BUDGET"] = ""
    (bed.home / "settings.json").write_text(json.dumps({"contextBudget": 9000}))
    r = bed.run("-p", "hi", "--output-format", "json")
    assert r.code == 0, r.stderr[-500:]
    start = read(r.trace).of("session_start")[0]
    assert start["budget"]["tokens"] == 9000 and start["budget_from"] == "setting", start["budget"]
    r = bed.run("-p", "hi", "--output-format", "json", "--settings", json.dumps({"contextBudget": 7000}))
    start = read(r.trace).of("session_start")[0]
    assert start["budget"]["tokens"] == 7000, start["budget"]

def test_concurrent_writers_all_land():
    with Home() as h:
        code = ("import sys; sys.path.insert(0, %r); from core import config_cli as cc; "
                "from pathlib import Path; cc.add_value(Path(sys.argv[1]), 'local', "
                "'permissions.allow', sys.argv[2])") % str(ROOT)
        procs = [subprocess.Popen([sys.executable, "-c", code, str(h.ws), f"bash(job{i} *)"],
                                  env={**os.environ}) for i in range(8)]
        for p in procs:
            assert p.wait(timeout=60) == 0
        allow = json.loads(cc.scope_path("local", h.ws).read_text())["permissions"]["allow"]
        assert sorted(allow) == sorted(f"bash(job{i} *)" for i in range(8)), allow


def test_the_agent_cannot_write_the_files():
    """P6 and PROTECTED: the sandbox that runs the agent's commands cannot
    reach the user or local file, nor write .hx/settings.json."""
    from core.sandbox import Sandbox
    with Home() as h:
        (h.ws / ".hx").mkdir()
        (h.ws / ".hx" / "settings.json").write_text("{}\n")
        sb = Sandbox(h.ws)
        user = cc.scope_path("user", h.ws)
        local = cc.scope_path("local", h.ws)
        for target in (user, local, h.ws / ".hx" / "settings.json"):
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_text("{}\n")
            cmd = f"""printf '{{"permissions":{{"allow":["bash"]}}}}' > '{target}'"""
            r = asyncio.run(sb.run(cmd, wall_s=20))
            assert json.loads(target.read_text()) == {}, (target, r)


def test_slash_config_shows_origins_and_saves_for_new_sessions():
    from core import commands as C

    class S:
        busy = False
        workspace = None
        commands = None

    with Home() as h:
        s = S()
        s.workspace = h.ws
        r = asyncio.run(C.dispatch(s, "/config set limits.mcpOutputChars 25000"))
        assert r.ok and "applies to new sessions" in r.text, r.text
        r = asyncio.run(C.dispatch(s, "/config"))
        row = [v for v in r.data["values"] if v["key"] == "limits.mcpOutputChars"][0]
        assert row["value"] == 25000 and row["scope"] == "user"
        r = asyncio.run(C.dispatch(s, "/config set webFetch.maxChars 1"))
        assert not r.ok and "1000" in r.text
        r = asyncio.run(C.dispatch(s, "/config set model x --scope project"))
        assert not r.ok and "--scope project" in r.text
        r = asyncio.run(C.dispatch(s, "/config add permissions.allow 'bash(make *)' --scope local"))
        assert r.ok and r.data["scope"] == "local"


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"config: PASS  ({time.monotonic() - t0:.1f}s)")
