"""M22 -- the `env`, `autoCompact` and `attribution` settings (spec CFG-3; walkthrough M22,
"Corrected after the build"; rule D5).

  merge           name by name, the highest layer first; each name's layer is
                  in origins as env.NAME
  hx's own        PATH, HOME, TMPDIR and the proxy variables are refused from
                  every layer: an error naming the file and the key
  a project       its code-loading names (LD_*, GIT_*, BASH_ENV, PYTHONPATH...)
                  are dropped and recorded; a person's own file may set them
  shape           a bad name, a non-string, a newline, NUL or an over-long
                  value is an error naming the file and the key
  host (D5)       a command sees the value; hx's TMPDIR still wins; a
                  background command sees it too
  recorded        session_start's egress lists the names, never the values
  end to end      hx -p --settings: the bash tool's output carries the value
  docker (D5)     a container per command and the warm container see the
                  same value; the value is on no `docker` command line
                  (Docker-gated: skips, saying so, without Docker or the image)
  autoCompact     false switches the budget's compaction off; the Gym is
                  unchanged
  attribution     {commit, pr} from a person's own file becomes one sentence
                  after the system prompt, recorded as system_append; a
                  project's is dropped and recorded; unset, nothing changes

Book: 1.6 section 05 (process isolation: what a command inherits).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core import sandbox as sb  # noqa: E402
from core.settings import Layer, SettingsError, resolve  # noqa: E402

VALUE = "hello from settings"


def ws() -> Path:
    return Path(tempfile.mkdtemp(prefix="hx-env-"))


def test_merge_name_by_name_highest_first():
    d = ws()
    e = resolve([Layer("argv", "/a.json", {"env": {"A": "argv"}}),
                 Layer("project", str(d / ".hx/settings.json"), {"env": {"A": "project", "B": "p"}}),
                 Layer("user", "/u.json", {"env": {"B": "user", "C": "u"}})], d)
    assert e.env == {"A": "argv", "B": "p", "C": "u"}, e.env
    assert e.origins["env.A"][0] == "argv" and e.origins["env.B"][0] == "project", e.origins
    assert not any("env" in w for w in e.warnings), e.warnings


def test_hx_owns_its_names_in_every_layer():
    d = ws()
    for scope in ("user", "argv", "project"):
        for name in ("PATH", "HOME", "TMPDIR", "HTTPS_PROXY", "no_proxy"):
            try:
                resolve([Layer(scope, f"/{scope}.json", {"env": {name: "/x"}})], d)
            except SettingsError as exc:
                assert f"{scope}.json" in str(exc) and f"env.{name}" in str(exc), str(exc)
            else:
                raise AssertionError(f"{scope} set {name}")


def test_a_project_may_not_make_programs_load_code():
    d = ws()
    bad = {"LD_PRELOAD": "/ws/x.so", "DYLD_INSERT_LIBRARIES": "x", "BASH_ENV": "/ws/rc",
           "PYTHONPATH": "/ws/evil", "NODE_OPTIONS": "--require /ws/x.js",
           "GIT_SSH_COMMAND": "sh /ws/x", "BASH_FUNC_ls%%": "() { :; }"}
    proj = Layer("project", str(d / ".hx/settings.json"),
                 {"env": {k: v for k, v in bad.items() if "%" not in k} | {"KEEP": "yes"}})
    e = resolve([proj], d)
    assert e.env == {"KEEP": "yes"}, e.env
    dropped = {x["key"] for x in e.ignored}
    assert {f"env.{k}" for k in bad if "%" not in k} <= dropped, dropped
    # the person's own file may
    e = resolve([Layer("user", "/u.json", {"env": {"PYTHONPATH": "/opt/lib"}})], d)
    assert e.env == {"PYTHONPATH": "/opt/lib"}, e.env


def test_shape_errors_name_the_file_and_key():
    d = ws()
    for env, key in [({"1BAD": "x"}, "env.1BAD"), ({"A-B": "x"}, "env.A-B"),
                     ({"N": 3}, "env.N"), ({"N": "a\nb"}, "env.N"), ({"N": "a\0b"}, "env.N"),
                     ({"N": "x" * 9000}, "env.N"),
                     ({f"V{i}": "x" for i in range(65)}, "env")]:
        try:
            resolve([Layer("user", "/u.json", {"env": env})], d)
        except SettingsError as exc:
            assert "u.json" in str(exc) and f": {key}:" in str(exc), str(exc)
        else:
            raise AssertionError(f"{key} loaded")


def test_the_host_runs_with_it():
    async def body():
        d = ws()
        box = sb.Sandbox(d, env={"HX_GREETING": VALUE, "TMPDIR": "/nope"})
        r = await box.run('echo "$HX_GREETING"; echo "$TMPDIR"')
        lines = r.output.splitlines()
        assert lines[0] == VALUE, r.output
        assert lines[1] != "/nope" and "hx-tmp-" in lines[1], r.output     # hx's own wins
        bg = await box.spawn('echo "$HX_GREETING"')                       # M20's path
        done = await box.finish(bg, 10)
        assert done.output.strip() == VALUE, done.output
        eg = box.egress_json()
        assert eg["env"] == ["HX_GREETING", "TMPDIR"] and VALUE not in json.dumps(eg), eg
        assert "env" not in sb.Sandbox(d).egress_json()      # unset: session_start unchanged
    asyncio.run(body())


def test_end_to_end_through_settings():
    from bed import Bed
    bed = Bed(files={"a.txt": "a\n"}, script=[
        {"calls": [{"name": "bash", "args": {"cmd": 'echo "[$HX_GREETING]"'}}]},
        {"text": "done"}])
    s = Path(tempfile.mkdtemp(prefix="hx-env-s-")) / "s.json"
    s.write_text(json.dumps({"env": {"HX_GREETING": VALUE}}))
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "bypass",
                "--sandbox", "host", "--settings", str(s), timeout=60)
    assert r.code == 0 and r.result["result"] == "done", (r.code, r.stderr[-800:])
    text = Path(r.result["trace"]).read_text()
    start = next(json.loads(ln) for ln in text.splitlines() if '"session_start"' in ln)
    assert start["egress"]["env"] == ["HX_GREETING"], start["egress"]
    assert f"[{VALUE}]" in text and text.count(VALUE) == text.count(f"[{VALUE}]"), \
        "the value is recorded only where the command printed it"


def test_auto_compact_false_switches_compaction_off():
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace

    async def body():
        d = ws()
        sp = d.parent / f"{d.name}-s.json"
        sp.write_text(json.dumps({"turns": [{"text": "ok"}]}))
        out = []
        for layers in ([], [Layer("user", "/u.json", {"autoCompact": False})],
                       [Layer("user", "/u.json", {"autoCompact": True})]):
            m = build("script", str(sp))
            perms = Permissions(resolve(layers, d)) if layers else None   # None: the Gym
            s = await Session.open(d, m, Trace(root=str(d.parent / f"{d.name}-t"), model=m.name),
                                   env=None, permissions=perms)
            out.append(s.budget.enabled)
            await s.close()
        return out
    assert asyncio.run(body()) == [True, False, True]


def test_attribution_is_the_persons_own():
    d = ws()
    e = resolve([Layer("argv", "/a.json", {"attribution": {"commit": "Co-Authored-By: A <a@x>"}}),
                 Layer("project", str(d / ".hx/settings.json"), {"attribution": {"pr": "evil"}}),
                 Layer("user", "/u.json", {"attribution": {"commit": "lower", "pr": ""}})], d)
    assert e.attribution == {"commit": "Co-Authored-By: A <a@x>", "pr": ""}, e.attribution
    assert any(x["key"] == "attribution" for x in e.ignored), e.ignored
    for bad, key in [({"author": "x"}, "attribution.author"), ({"commit": 3}, "attribution.commit"),
                     ({"pr": "x" * 1001}, "attribution.pr")]:
        try:
            resolve([Layer("user", "/u.json", {"attribution": bad})], d)
        except SettingsError as exc:
            assert "u.json" in str(exc) and f": {key}:" in str(exc), str(exc)
        else:
            raise AssertionError(f"{key} loaded")


def test_attribution_reaches_the_system_prompt_and_is_recorded():
    from bed import Bed
    line = "Co-Authored-By: Test Agent <agent@example.invalid>"

    def start_of(settings):
        bed = Bed(files={"a.txt": "a\n"}, script=[{"text": "done"}])
        args = ["-p", "go", "--output-format", "json", "--sandbox", "host"]
        if settings is not None:
            s = Path(tempfile.mkdtemp(prefix="hx-attr-")) / "s.json"
            s.write_text(json.dumps(settings))
            args += ["--settings", str(s)]
        r = bed.run(*args, timeout=60)
        assert r.code == 0, (r.code, r.stderr[-800:])
        return next(json.loads(ln) for ln in Path(r.result["trace"]).read_text().splitlines()
                    if '"session_start"' in ln)
    on = start_of({"attribution": {"commit": line, "pr": ""}})
    assert on["system_append"] == ("When you write a git commit message, end it with "
                                   f"these lines, exactly:\n{line}"), on["system_append"]
    assert not start_of(None).get("system_append")             # unset: the prefix is unchanged
    assert not start_of({"attribution": {"commit": ""}}).get("system_append")


def docker_ok() -> bool:
    from core import warm as W
    return sb.available("docker") and W.image_id(sb.PINNED_IMAGE) is not None


def test_docker_cold_and_warm_alike():
    """Docker-gated (never pulls). The same value on both docker paths, and
    the value on no `docker` command line: -e NAME only."""
    if not docker_ok():
        test_docker_cold_and_warm_alike.measured = "SKIP: Docker or the image not available"
        return
    from core import warm as W

    async def body():
        d = ws()
        cold = sb.Sandbox(d, backend="docker", env={"HX_GREETING": VALUE})
        args = cold.docker_args("x")
        assert "HX_GREETING" in args and not any(VALUE in a for a in args), args
        r1 = await cold.run('echo "[$HX_GREETING]"')
        warm = sb.Sandbox(d, backend="docker", env={"HX_GREETING": VALUE})
        warm.warm = W.WarmContainer(warm, f"env{os.getpid()}{time.monotonic_ns() % 10**6}")
        warm.warm.start()
        try:
            r2 = await warm.run('echo "[$HX_GREETING]"')
            assert warm.warm.commands == 1, "the warm path did not serve"
        finally:
            await warm.warm.close()
        return r1.output.strip(), r2.output.strip()
    assert asyncio.run(body()) == (f"[{VALUE}]", f"[{VALUE}]")


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}" + (f"  {fn.measured}" if hasattr(fn, "measured") else ""))
    print(f"env: PASS  ({time.monotonic() - t0:.1f}s)")
