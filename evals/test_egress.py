"""M9: core/egress.py, offline. Free, no key.

The containment ROWS (network, DNS, outside writes, home and credential
reads, protected writes) live in evals/security/escape_suite.py, per backend.
This file checks the properties around them: one credential list, one
protect list, a backend choice that fails closed, and the two profile facts
the build found by breaking them.
"""
from __future__ import annotations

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


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        f()
        print(f"  ok  {n}")
    print("egress: PASS")
