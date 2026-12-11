"""M14, M15 -- hx on a real pseudo-terminal (spec TUI-2, TUI-6, TUI-10, OBS-3,
NFR-1, NFR-2; walkthrough M15 section 21).

Only what a terminal can show is tested here; everything else is in-process
(evals/test_tui.py). The driver is evals/term.py: a pty pair at 80x24, the
lenient vt.py emulator (prompt_toolkit's measured vocabulary -- a twelfth code
raises), and an answer to CSI 6 n. macOS and Linux only. Free: the scripted
model everywhere, and OpenRouter only to build a client that sends nothing.

    time to prompt   <= 1.0 s, five runs, scripted and OpenRouter (NFR-1)
    Esc to idle      <= 500 ms from the Esc BYTE, during `sleep 30`; no process
                     of the killed group survives (NFR-2)
    first token      visible within 400 ms of a 300 ms scripted first token
    a dialog         answered by real key bytes
    a steer          typed while a tool runs, delivered in the same exchange
    plain output     NO_COLOR: no colour codes; stdout a pipe: line mode, no
                     escape bytes; stdin a pipe: exit 2
    Esc Esc (M17)    on an idle, empty prompt: the rewind menu, an action by
                     key bytes, the file back and the message back (TUI-6)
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
sys.path.insert(0, str(ROOT))

from core.trace import read                                     # noqa: E402
from evals.term import ESC, Tty                                  # noqa: E402

REPLY = "Streaming works in a terminal, and the line is redrawn as it grows. " * 3


def test_time_to_prompt():
    for provider in ("script", "openrouter"):
        if provider == "openrouter":
            try:
                from core import config
                config.require_key("openrouter")
            except SystemExit:
                print("    (openrouter: no key configured; skipped)")
                continue
        ms = []
        for _ in range(5):
            t = Tty.start(provider=provider)
            try:
                t.wait_for("hx>", 10)
                ms.append(round((t.first_prompt_at - t.t0) * 1000))
            finally:
                t.close()
        test_time_to_prompt.measured = getattr(test_time_to_prompt, "measured", {})
        test_time_to_prompt.measured[provider] = sorted(ms)
        trend(provider, sorted(ms))
        assert max(ms) <= 1000, (provider, ms)


SNAPSHOT = ROOT / "evals" / "snapshots" / "startup.json"


def trend(provider: str, ms: list[int]) -> None:
    """M22: NFR-1 has held since M15 but drifts (walkthrough M22 section 05.4).
    Each run's five numbers go to startup.json, keyed by version and machine
    kind, and the change from the previous entry is printed. The threshold is
    still the only failure; the trend is for the README."""
    import json as _json
    import platform
    from core.buildinfo import version
    key = f"{version()} {platform.system()}-{platform.machine()}"
    data = _json.loads(SNAPSHOT.read_text()) if SNAPSHOT.exists() else {}
    rows = data.setdefault(provider, {})
    prev = next((v for k, v in reversed(list(rows.items())) if k != key), None)
    rows[key] = ms
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(_json.dumps(data, indent=1) + "\n")
    if prev:
        print(f"    {provider}: fastest {ms[0] - prev[0]:+d} ms, slowest {ms[-1] - prev[-1]:+d} ms "
              "against the previous entry")


def test_esc_reaches_idle_within_500_ms_and_leaves_no_process():
    marker = "30.4242"
    t = Tty.start(script=[{"calls": [{"name": "bash", "args": {"cmd": f"sleep {marker}"}}]},
                          {"text": "stopped"}], flags=["--permission-mode", "bypass"])
    try:
        t.wait_for("hx>", 10)
        t.type("run the long thing\r")
        pid = None
        end = time.monotonic() + 10
        while pid is None and time.monotonic() < end:
            out = subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True,
                                 text=True).stdout.split()
            pid = int(out[0]) if out else None
            time.sleep(0.02)
        assert pid, "the tool never started"
        pgid = os.getpgid(pid)
        time.sleep(0.2)
        t0 = time.monotonic()
        t.write(ESC)
        t.wait_for("⎋ interrupted", 5)
        ms = (time.monotonic() - t0) * 1000
        assert ms <= 500, ms
        try:
            os.killpg(pgid, 0)
            raise AssertionError("a process of the interrupted group survived")
        except ProcessLookupError:
            pass
        test_esc_reaches_idle_within_500_ms_and_leaves_no_process.measured = round(ms)
    finally:
        t.close()


def test_hx_streams_on_a_terminal():
    t = Tty.start(script=[{"text": REPLY, "stream": {"first_ms": 300, "every_ms": 10, "size": 6}}])
    try:
        t.wait_for("hx>", 10)
        time.sleep(0.2)
        t0 = time.monotonic()
        t.type("go\r")
        t_first = t.wait_for(REPLY[:12], 10)
        ttfv = (t_first - t0) * 1000
        t.wait_for("end_turn", 20)
        assert REPLY.strip() in t.text().replace("\n", ""), t.text()
        assert b"\x1b[" in bytes(t.raw)
        assert ttfv <= 300 + 400, ttfv
        test_hx_streams_on_a_terminal.measured = round(ttfv)
    finally:
        t.close()
    assert t.error is None, t.error


def test_a_dialog_answered_by_key_bytes():
    t = Tty.start(script=[{"calls": [{"name": "bash", "args": {"cmd": "sed -n 1p a.txt"}}]},
                          {"text": "printed it"}], files={"a.txt": "first line\n"},
                  flags=["--permission-mode", "default"])
    try:
        t.wait_for("hx>", 10)
        t.type("show the first line\r")
        t.wait_for("needs your approval", 10)
        t.wait_for("1-3 or", 3)                            # armed
        t.type("1")
        t.wait_for("end_turn", 10)
        assert "first line" in t.text()
        rec = read(t.trace())
        pd = [e for e in rec.of("policy_decision") if e["tool"] == "bash"][0]
        assert pd["answered"] == "approver" and pd["approved"] is True
    finally:
        t.close()


def test_a_project_mcp_server_is_approved_on_the_terminal():
    """M21 (X3): a trusted folder's server asks twice before the screen starts
    -- start it, then give its tools -- answered by typed numbers; the banner
    then names it, and the approval is pinned for the next session."""
    import json as _json
    entry = {"mcpServers": {"notes": {"command": sys.executable,
                                      "args": [str(ROOT / "evals" / "fixtures" / "mcp_server.py")]}}}
    t = Tty.start(files={".hx/mcp.json": _json.dumps(entry)})
    try:
        t.wait_for("Trust this folder", 10)                 # .hx/mcp.json is in the trust hash
        t.type("y\r")
        t.wait_for("MCP server notes", 10)
        t.wait_for("3. Never", 5)
        time.sleep(0.2)
        t.type("1\r")                                      # yes, start it to see its tools
        t.wait_for("search_notes", 10)
        t.wait_for("2. ", 5)
        time.sleep(0.2)
        t.type("1\r")                                      # give these tools to the model
        t.wait_for("hx>", 10)
        assert re.search(r"mcp\s+notes 5", t.text()), t.text()[-1500:]
    finally:
        t.close()
    pins = list(t.home.glob("projects/*/mcp-approvals.json"))
    assert pins and "notes" in pins[0].read_text(), list(t.home.rglob("*approvals*"))


def _slow_server(home: Path, delay: float, tag: str) -> None:
    import json as _json
    home.mkdir(parents=True, exist_ok=True)
    (home / "mcp.json").write_text(_json.dumps({"mcpServers": {"notes": {
        "command": sys.executable,
        "args": [str(ROOT / "evals" / "fixtures" / "mcp_server.py"),
                 "--start-delay", str(delay), "--store", tag]}}}))


def test_a_slow_server_connects_behind_the_prompt():
    """M22 (NFR-1, D7): a user server that takes 2 s to answer initialize does
    not delay the prompt; the first message waits for it, and the first
    request's tool block holds its tools."""
    tag = f"slow-{os.getpid()}"
    t = Tty.start(script=[{"text": "ok"}], _home_setup=lambda h: _slow_server(h, 2.0, tag))
    try:
        t.wait_for("hx>", 10)
        ms = round((t.first_prompt_at - t.t0) * 1000)
        assert ms <= 1000, ms
        assert re.search(r"mcp\s+notes connecting", t.text()), t.text()[-800:]
        t.type("hello\r")
        t.wait_for("end_turn", 15)
        start = read(t.trace()).of("session_start")[0]
        assert any(n.startswith("mcp__notes__") for n in start["tools"]), start["tools"]
        test_a_slow_server_connects_behind_the_prompt.measured = ms
    finally:
        t.close()


def test_quitting_at_the_prompt_leaves_no_server():
    """M22: Ctrl+D before the first message cancels the handshakes and ends
    any server already started."""
    tag = f"quit-{os.getpid()}"
    t = Tty.start(_home_setup=lambda h: _slow_server(h, 3.0, tag))
    try:
        t.wait_for("hx>", 10)
        time.sleep(0.3)
        assert subprocess.run(["pgrep", "-f", tag], capture_output=True).returncode == 0, \
            "the server never started"
        t.write(b"\x04")
        t.p.wait(10)
        time.sleep(0.3)
        left = subprocess.run(["pgrep", "-f", tag], capture_output=True, text=True).stdout.split()
        assert not left, f"server outlived hx: {left}"
    finally:
        t.close()


def test_a_steer_typed_while_a_tool_runs():
    t = Tty.start(script=[{"calls": [{"name": "bash", "args": {"cmd": "sleep 1"}}]},
                          {"text": "done with pytest"}], flags=["--permission-mode", "bypass"])
    try:
        t.wait_for("hx>", 10)
        t.type("run it\r")
        t.wait_for("sleep 1", 5)
        t.type("use pytest\r")
        t.wait_for("queued", 3)
        t.wait_for("end_turn", 10)
        rec = read(t.trace())
        assert [e["text"] for e in rec.of("user_steer")] == ["use pytest"]
        assert len(rec.of("exchange_start")) == 1
    finally:
        t.close()


def test_no_color_and_pipes():
    t = Tty.start(script=[{"text": "**bold** and `code`"}], env={"NO_COLOR": "1"})
    try:
        t.wait_for("hx>", 10)
        t.type("go\r")
        t.wait_for("end_turn", 10)
    finally:
        t.close()
    raw = bytes(t.raw).decode(errors="replace")
    colours = re.findall(r"\x1b\[[0-9;]*(?:3[0-9]|9[0-7]|38;5;[0-9]+)[0-9;]*m", raw)
    assert not colours, colours[:5]
    # stdout a pipe, stdin a terminal: line mode, not one escape byte
    import pty
    td = Path(tempfile.mkdtemp())
    (td / "ws").mkdir()
    sp = td / "s.json"
    sp.write_text('{"turns": [{"text": "plain reply"}]}')
    master, slave = pty.openpty()
    p = subprocess.Popen([sys.executable, "-I", str(ROOT / "hx.py"), "--workspace",
                          str(td / "ws"), "--provider", "script", "--model", str(sp)],
                         stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env={**os.environ, "HX_HOME": str(td / "home"), "HX_SANDBOX": "host"})
    os.close(slave)
    os.write(master, b"hello\n")
    time.sleep(1.5)
    os.write(master, b"\x04")
    out, err = p.communicate(timeout=20)
    os.close(master)
    assert b"plain reply" in out, (out, err)
    assert b"\x1b" not in out, out
    # stdin a pipe: that is print mode's job
    r = subprocess.run([sys.executable, "-I", str(ROOT / "hx.py"), "--workspace", str(td / "ws"),
                        "--provider", "script", "--model", str(sp)], input="hi",
                       capture_output=True, text=True, env={**os.environ,
                                                            "HX_HOME": str(td / "home")})
    assert r.returncode == 2 and "hx -p" in r.stderr, r


def test_esc_esc_rewinds_on_a_real_terminal():
    """M17 (TUI-6): Esc Esc through real terminal bytes, the menu, an action,
    the file back on disk and the message back in the prompt."""
    t = Tty.start(script=[
        {"calls": [{"name": "write_file", "args": {"path": "a.txt", "content": "one\n"}}]},
        {"text": "made a"},
        {"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
        {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                                   "new_text": "two"}}]},
        {"text": "changed a"}], flags=["--permission-mode", "bypass"])
    try:
        t.wait_for("hx>", 10)
        t.type("make a\r")
        t.wait_for("made a", 10)
        t.type("change a\r")
        t.wait_for("changed a", 10)
        time.sleep(0.3)
        t.write(ESC)
        time.sleep(0.15)
        t.write(ESC)
        t.wait_for("? rewind", 5)
        time.sleep(0.6)                                    # the dialog arms
        t.write(b"1")
        t.wait_for("Restore code and conversation", 5)
        time.sleep(0.6)
        t.write(b"1")
        t.wait_for("rewound to #2", 5)
        t.wait_for("hx> change a", 5)                      # the message, back and unsent
        assert (t.ws / "a.txt").read_text() == "one\n"
    finally:
        t.close()


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        m = getattr(fn, "measured", "")
        print(f"  ok  {name}" + (f"  {m}" if m != "" else ""))
    print(f"tty: PASS  ({time.monotonic() - t_all:.1f}s)")
