"""M14 -- hx chat under a real pseudo-terminal (spec TUI-2; walkthrough section 20).

The renderer's styled path only runs when stdout is a terminal, so this test
gives it one: os.openpty(), an 80x24 window, a scripted model that streams
its first token 300 ms into the call. It checks that the bytes on the
terminal use only the renderer's vocabulary (evals/vt.py raises otherwise),
that the final screen holds the reply, and how long the first reply
characters took to appear after Enter. macOS and Linux only.
"""
from __future__ import annotations

import fcntl
import json
import os
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals import vt                                            # noqa: E402

REPLY = "Streaming works in a terminal, and the line is redrawn as it grows. " * 3


def read_until(fd, needle: bytes, buf: bytearray, timeout: float = 20) -> float | None:
    end = time.monotonic() + timeout
    while needle not in buf:
        left = end - time.monotonic()
        if left <= 0:
            return None
        r, _, _ = select.select([fd], [], [], left)
        if r:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return None
            if not chunk:
                return None
            buf.extend(chunk)
    return time.monotonic()


def test_hx_chat_streams_on_a_terminal():
    td = Path(tempfile.mkdtemp())
    (td / "ws").mkdir()
    script = td / "s.json"
    script.write_text(json.dumps({"turns": [{"text": REPLY, "stream": {
        "first_ms": 300, "every_ms": 10, "size": 6}}]}))
    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    env = {**os.environ, "HX_HOME": str(td / "home"), "HX_SANDBOX": "host", "TERM": "xterm-256color"}
    env.pop("NO_COLOR", None)
    p = subprocess.Popen([sys.executable, "-I", str(ROOT / "hx.py"), "chat", "--workspace",
                          str(td / "ws"), "--provider", "script", "--model", str(script)],
                         stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
    os.close(slave)
    buf = bytearray()
    try:
        assert read_until(master, b"hx> ", buf), buf.decode(errors="replace")
        t0 = time.monotonic()
        os.write(master, b"go\n")
        t_first = read_until(master, REPLY[:12].encode(), buf)
        assert t_first is not None, buf.decode(errors="replace")
        ttfv_ms = (t_first - t0) * 1000
        end = time.monotonic() + 20
        while buf.count(b"hx> ") < 2 and time.monotonic() < end:   # the prompt again
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                buf.extend(os.read(master, 65536))
        os.write(master, b"\x04")                      # Ctrl-D: close the session
        p.wait(timeout=20)
        try:
            while True:
                r, _, _ = select.select([master], [], [], 0.2)
                if not r:
                    break
                chunk = os.read(master, 65536)
                if not chunk:
                    break
                buf.extend(chunk)
        except OSError:
            pass
    finally:
        if p.poll() is None:
            p.kill()
        os.close(master)
    out = buf.decode("utf-8", errors="replace")
    assert "\x1b[" in out, "no escape codes at all: the styled path did not run"
    screen = vt.Screen(80).feed(out).text()           # raises on a fourth cursor code
    flat = screen.replace("\n", "")                  # rows joined: hard wraps cut mid-word
    assert REPLY.strip() in flat, screen
    assert "end_turn" in screen
    # The first token comes 300 ms into the call; the session's own work before
    # the call (assembly, the trace) is in this number too, unlike the pipe test.
    assert ttfv_ms <= 300 + 400, ttfv_ms
    test_hx_chat_streams_on_a_terminal.measured = round(ttfv_ms)


if __name__ == "__main__":
    t0 = time.monotonic()
    test_hx_chat_streams_on_a_terminal()
    print(f"  ok  test_hx_chat_streams_on_a_terminal  (first reply text "
          f"{test_hx_chat_streams_on_a_terminal.measured} ms after Enter)")
    print(f"tty: PASS  ({time.monotonic() - t0:.1f}s)")
