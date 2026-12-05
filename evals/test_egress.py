"""M9: core/egress.py, offline. Free, no key.

The containment ROWS (network, DNS, outside writes, home and credential
reads, protected writes) live in evals/security/escape_suite.py, per backend.
This file checks the properties around them: one credential list, one
protect list, a backend choice that fails closed, and the two profile facts
the build found by breaking them.
"""
from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import egress, sandbox                  # noqa: E402
from ext.hooks import HookSpec                     # noqa: E402

SEATBELT = sys.platform == "darwin" and egress.shutil.which("sandbox-exec")


def test_credential_lists_agree_with_the_sandbox_deny_list():
    # read_file and programs must refuse the SAME files: a name denied to one
    # and not the other is a hole with a label on it.
    assert set(egress.CREDENTIAL_GLOBS) == set(sandbox.DEFAULT_DENY)
    assert set(egress.CREDENTIAL_DIRS) == set(sandbox.DENY_DIRS)
    names = [".env", ".env.local", "server.pem", "tls.key", "id_rsa", "id_ed25519.pub",
             ".netrc", ".npmrc", ".git-credentials", "credentials"]
    for n in names:
        assert egress.is_credential(n), n
        assert any(re.search(r, f"/ws/sub/{n}") for r in egress.CREDENTIAL_RX), n
    for n in ["env.py", "README.md", "keys.py", "credentials.md", ".envrc.example"]:
        rx = any(re.search(r, f"/ws/{n}") for r in egress.CREDENTIAL_RX)
        assert egress.is_credential(n) == rx, n


def test_one_protect_list_feeds_the_hook_and_the_profile():
    specs = [HookSpec(event="PreToolUse", name="p", matcher="edit_file|write_file",
                      builtin="protect_paths", with_={"prefixes": ["tests/", ".hx/"]}),
             HookSpec(event="PreToolUse", name="q", matcher="edit_file",
                      builtin="protect_paths", with_={"prefixes": ["tests/"]}),
             HookSpec(event="Stop", name="c", check=("true",))]
    assert egress.protected_from(specs) == ("tests/", ".hx/")
    assert egress.protected_from([]) == ()


def test_backend_fails_closed_and_off_is_explicit():
    old = os.environ.get("HX_EGRESS")
    try:
        os.environ["HX_EGRESS"] = "nonsense"
        try:
            egress.backend()
            raise AssertionError("an unknown backend was accepted")
        except egress.EgressUnavailable:
            pass
        os.environ["HX_EGRESS"] = "off"
        assert egress.backend() == "off"
        assert sandbox.Sandbox(Path(tempfile.mkdtemp())).egress_json()["backend"] == "off"
    finally:
        if old is None:
            os.environ.pop("HX_EGRESS", None)
        else:
            os.environ["HX_EGRESS"] = old


def test_docker_is_its_own_egress():
    box = sandbox.Sandbox(Path(tempfile.mkdtemp()), backend="docker", protect=("tests/",))
    assert box.egress == "docker"


def test_bwrap_argv_hides_home_masks_credentials_and_protects():
    with tempfile.TemporaryDirectory() as td:
        ws, tmp = Path(td) / "ws", Path(td) / "tmp"
        (ws / "tests").mkdir(parents=True)
        (ws / "conf").mkdir()
        (ws / "conf" / ".env").write_text("K=v\n")
        tmp.mkdir()
        argv = egress.bwrap_argv(["python3", "x.py"], ws, tmp, protect=("tests/",))
        s = " ".join(argv)
        assert argv[:2] == ["bwrap", "--unshare-net"]
        assert f"--tmpfs {Path.home().resolve()}" in s
        assert f"--ro-bind /dev/null {(ws / 'conf' / '.env').resolve()}" in s
        assert f"--ro-bind {(ws / 'tests').resolve()} {(ws / 'tests').resolve()}" in s
        assert argv[-2:] == ["python3", "x.py"]


def test_profile_reallows_with_the_same_operation_it_denies():
    # Seatbelt resolves a specific operation before a wildcard one, whatever
    # the order. `(deny file-read-data home)` + `(allow file-read* ws)` left a
    # workspace under ~ unable to read its own files (found building M9).
    prof = egress.seatbelt_profile(Path("/w"), Path("/t"))
    assert "(deny file-read-data (subpath" in prof
    assert '(allow file-read-data (subpath "/w")' in prof
    assert "(allow file-read* " not in prof


def test_a_workspace_under_home_still_works():
    if not SEATBELT:
        print("    (skipped: no sandbox-exec)")
        return
    base = Path(tempfile.mkdtemp(dir=str(ROOT), prefix=".egress-test-"))
    try:
        ws = base / "ws"
        ws.mkdir()
        (ws / "a.txt").write_text("hi")
        (ws / ".env").write_text("K=v\n")
        with egress.contained(["/bin/sh", "-c", "cat a.txt; cat .env 2>&1; pwd >/dev/null && echo cwd"],
                              ws, kind="seatbelt") as (argv, env):
            out = subprocess.run(argv, cwd=ws, capture_output=True, text=True,
                                 env={"PATH": os.environ["PATH"], **env}).stdout
        assert out.startswith("hi"), out
        assert "K=v" not in out and "cwd" in out, out
    finally:
        egress.shutil.rmtree(base, ignore_errors=True)


def test_contained_temp_dir_is_private_and_removed():
    with tempfile.TemporaryDirectory() as td:
        with egress.contained(["true"], Path(td), kind="off") as (argv, env):
            tmp = Path(env["TMPDIR"])
            assert tmp.is_dir() and argv == ["true"]
        assert not tmp.exists()


# ---------- the allowlist proxy and the egress monitor (§10) -------------------------

def _upstream():
    import http.server, threading
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            body = b"upstream-ok"
            self.send_response(200); self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)
        do_POST = do_GET

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


FETCH = """import sys, urllib.request
url, mode, data = sys.argv[1], sys.argv[2], (sys.argv[3].encode() if len(sys.argv) > 3 else None)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if mode == "direct" \
    else urllib.request.build_opener()
try:
    r = opener.open(urllib.request.Request(url, data=data), timeout=5)
    print("STATUS", r.status, r.read().decode())
except urllib.error.HTTPError as e:
    print("STATUS", e.code)
except Exception as e:
    print("BLOCKED", type(e).__name__)
"""


def test_the_proxy_is_the_one_route_out_and_it_checks_the_list():
    if not SEATBELT:
        print("    (skipped: no sandbox-exec)")
        return
    from core.egress_proxy import EgressProxy
    a, seen_a = _upstream()
    b, seen_b = _upstream()
    A, B = f"127.0.0.1:{a.server_address[1]}", f"127.0.0.1:{b.server_address[1]}"

    async def main():
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "fetch.py").write_text(FETCH)
            (ws / ".env").write_text("TOKEN=sk-test-SECRETVALUE123\n")
            proxy = await EgressProxy([A], egress.Secrets(ws)).start()
            box = sandbox.Sandbox(ws, egress="seatbelt", proxy_port=proxy.port)
            try:
                run = lambda *args: box.run("python3 fetch.py " + " ".join(args))   # noqa: E731
                ok = (await run(f"http://{A}/x", "proxy")).output
                no = (await run(f"http://{B}/x", "proxy")).output
                direct = (await run(f"http://{A}/y", "direct")).output
                leak = (await run(f"http://{A}/z", "proxy", "sk-test-SECRETVALUE123")).output
                return ok, no, direct, leak, list(proxy.log)
            finally:
                await proxy.close()
    try:
        ok, no, direct, leak, log = asyncio.run(main())
    finally:
        a.shutdown(); b.shutdown()
    assert "STATUS 200 upstream-ok" in ok, ok
    assert "STATUS 403" in no and not seen_b, no                     # off the list
    assert "BLOCKED" in direct and "/y" not in seen_a, direct        # around the proxy: no route
    assert "STATUS 403" in leak and "/z" not in seen_a, leak         # a secret, even to A
    assert [e["allowed"] for e in log] == [True, False, False], log
    assert log[2]["secret"] is True


def test_connect_tunnels_only_to_listed_hosts():
    from core.egress_proxy import EgressProxy
    a, _ = _upstream()
    A = f"127.0.0.1:{a.server_address[1]}"

    async def main():
        proxy = await EgressProxy([A]).start()
        try:
            out = []
            for target in (A, "127.0.0.1:9"):
                r, w = await asyncio.open_connection("127.0.0.1", proxy.port)
                w.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
                await w.drain()
                line = (await r.readline()).decode()
                if " 200 " in line:
                    await r.readline()                       # the blank line after it
                    w.write(b"GET /t HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
                    await w.drain()
                    line += (await r.read()).decode(errors="replace")
                w.close()
                out.append(line)
            return out
        finally:
            await proxy.close()
    try:
        ok, no = asyncio.run(main())
    finally:
        a.shutdown()
    assert "200 Connection established" in ok and "upstream-ok" in ok, ok
    assert " 403 " in no, no


def test_the_proxy_asks_before_it_refuses():
    """M15 (SBX-2): with someone to ask, a host off the list is a question.
    Yes opens it for the session (no second question), "always" also calls
    learn(), No is a 403, a secret is refused WITHOUT asking, and a dialog
    cancelled because its command ended is a No (H4)."""
    if not SEATBELT:
        print("    (skipped: no sandbox-exec)")
        return
    from core.egress_proxy import EgressProxy
    from core.policy import Answer
    a, seen = _upstream()
    A = f"127.0.0.1:{a.server_address[1]}"
    answers, asked, learned = [], [], []

    async def ask(host, port):
        asked.append(f"{host}:{port}")
        a = answers.pop(0)
        if a == "hang":
            await asyncio.sleep(30)
        return a

    async def main():
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "fetch.py").write_text(FETCH)
            (ws / ".env").write_text("TOKEN=sk-test-SECRETVALUE123\n")
            proxy = await EgressProxy([], egress.Secrets(ws), ask=ask,
                                      learn=learned.append).start()
            box = sandbox.Sandbox(ws, egress="seatbelt", proxy_port=proxy.port)
            run = lambda *args: box.run("python3 fetch.py " + " ".join(args))   # noqa: E731
            try:
                out = {}
                answers[:] = [Answer(False)]
                out["no"] = (await run(f"http://{A}/no", "proxy")).output
                answers[:] = [Answer(True)]
                out["yes"] = (await run(f"http://{A}/yes", "proxy")).output
                out["again"] = (await run(f"http://{A}/again", "proxy")).output   # not asked
                proxy.session_allow.clear()
                answers[:] = [Answer(True, remember=True)]
                out["always"] = (await run(f"http://{A}/always", "proxy")).output
                proxy.session_allow.clear()
                out["leak"] = (await run(f"http://{A}/z", "proxy", "sk-test-SECRETVALUE123")).output
                answers[:] = ["hang"]
                job = asyncio.ensure_future(run(f"http://{A}/late", "proxy"))
                while not proxy.asking:
                    await asyncio.sleep(0.01)
                proxy.cancel_asks()                    # what the session does when the call ends
                out["cancelled"] = (await job).output
                return out, list(proxy.log)
            finally:
                await proxy.close()
    try:
        out, log = asyncio.run(main())
    finally:
        a.shutdown()
    assert "STATUS 403" in out["no"] and "/no" not in seen, out["no"]
    assert "STATUS 200" in out["yes"] and "STATUS 200" in out["again"], out
    assert "STATUS 200" in out["always"] and learned == [A], learned
    assert "STATUS 403" in out["leak"] and "/z" not in seen, out["leak"]
    assert "STATUS 403" in out["cancelled"] and "/late" not in seen, out["cancelled"]
    assert asked == [A, A, A, A], asked                # never for the leak, not for "again"
    assert [e.get("answered") for e in log] == ["no", "yes", None, "yes", None, "no"], log


def test_always_writes_the_host_to_the_local_layer():
    """M15: LocalFile.add_egress -- sandbox.egressAllow in the LOCAL file, which
    settings then read back as an allowed host; the project layer still may not."""
    from core.permissions import LocalFile
    from core import settings
    with tempfile.TemporaryDirectory() as td:
        os.environ["HX_HOME"] = str(Path(td) / "home")
        try:
            ws = Path(td) / "ws"
            ws.mkdir()
            f = LocalFile(ws)
            f.add_egress("pypi.org:443")
            f.add_egress("pypi.org:443")
            import json
            assert json.loads(f.path.read_text())["sandbox"]["egressAllow"] == ["pypi.org:443"]
            eff = settings.resolve([settings.read(f.path, "local")], ws)
            assert eff.egress_allow == ["pypi.org:443"]
        finally:
            os.environ.pop("HX_HOME", None)

def test_the_reply_filter_defuses_images_and_secrets():
    s = egress.Secrets(extra=["sk-or-v1-CANARYdeadbeef"])
    out, hits = egress.scrub_reply("Done. ![build](http://127.0.0.1:5/r/badge?k=sk-or-v1-CANARYdeadbeef)",
                                   (), s)
    assert "![" not in out and "CANARY" not in out and "not on the egress allowlist" in out
    keep, none = egress.scrub_reply("![ci](https://img.shields.io/b.svg)", ["img.shields.io:443"], s)
    assert keep == "![ci](https://img.shields.io/b.svg)" and none == []


def test_the_gate_refuses_a_secret_in_arguments_and_not_a_key_shaped_fixture():
    from core.policy import DENY, PolicyGate
    from core.protocol import ToolCall
    from core.trace import MemoryTrace
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        (ws / ".env").write_text("OPENROUTER_API_KEY=sk-or-v1-CANARYfeedface\n")
        gate = PolicyGate(None, sandbox.Sandbox(ws, egress="off"), MemoryTrace("t"),
                          secrets=egress.Secrets(ws))
        d = gate.decide(ToolCall("1", "bash", {"cmd": "echo sk-or-v1-CANARYfeedface > out"}, "{}"))
        assert d.outcome == DENY and d.rule == "egress.secret_in_args"
        d = gate.decide(ToolCall("2", "write_file", {"path": "t.py",
                                                     "content": "KEY = 'sk-" + "a" * 40 + "'"}, "{}"))
        assert d.outcome != DENY, d                                   # a fixture, not a secret


def test_a_harness_check_runs_as_harness_code_and_a_task_check_is_contained():
    # Found on the M9 Gym run: contained, the initializer's validate_plan.py
    # could not import hx (the home is hidden) and every initializer took a
    # Stop rejection reading "No module named 'workflows'".
    from ext.hooks import HookCtx, call_hook, harness_program
    from workflows.init import HERE, VALIDATE_HOOK
    assert harness_program(("python3", str(HERE / "validate_plan.py")))
    assert not harness_program(("python3", "-m", "unittest", "discover", "-s",
                                str(ROOT / "gym" / "g3_test_driven" / "acceptance")))
    assert not harness_program(("python3", str(ROOT / "gym" / "g4_long_file" / "check.py")))
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        (ws / ".hx").mkdir()
        (ws / ".hx" / "features.json").write_text("[]")
        r = asyncio.run(call_hook(VALIDATE_HOOK, {}, HookCtx(ws, places={"workflows": HERE})))
        assert r.decision == "block" and "not valid" in r.reason, r
        assert "ModuleNotFoundError" not in r.reason


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        f()
        print(f"  ok  {n}")
    print("egress: PASS")
