"""M15 -- a pseudo-terminal driver: a small pexpect without pexpect (spec OBS-3;
walkthrough section 21).

A pty pair at 80x24, a reader thread that feeds every byte to evals/vt.py's
LENIENT screen (prompt_toolkit's measured vocabulary; a twelfth code raises),
and an answer to the cursor position request (CSI 6 n), so prompt_toolkit
never waits its 2 s CPR timeout. Keys are bytes written to the master side.
macOS and Linux only.
"""
from __future__ import annotations

import fcntl
import json
import os
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals import vt                                            # noqa: E402

ROWS, COLS = 24, 80
ESC, ENTER, CTRL_C, CTRL_D, SHIFT_TAB, CTRL_J = b"\x1b", b"\r", b"\x03", b"\x04", b"\x1b[Z", b"\n"


class Tty:
    def __init__(self, p, master, home: Path, ws: Path):
        self.p, self.master, self.home, self.ws = p, master, home, ws
        self.raw = bytearray()
        self.screen = vt.Screen(COLS, strict=False)
        self.error: Exception | None = None
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.first_prompt_at: float | None = None
        self._dec = __import__("codecs").getincrementaldecoder("utf-8")("replace")
        threading.Thread(target=self._pump, daemon=True).start()

    @classmethod
    def start(cls, script: list | None = None, flags=(), files: dict | None = None,
              provider: str = "script", env: dict | None = None, prompt: str | None = None,
              _home_setup=None):
        td = Path(tempfile.mkdtemp(prefix="hx-tty-"))
        if _home_setup is not None:
            _home_setup(td / "home")
        ws = td / "ws"
        ws.mkdir()
        for rel, text in (files or {}).items():
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text(text)
        argv = [sys.executable, "-I", str(ROOT / "hx.py"), "--workspace", str(ws), *flags]
        if provider == "script":
            sp = td / "script.json"
            sp.write_text(json.dumps({"turns": script or [{"text": "ok"}]}))
            argv += ["--provider", "script", "--model", str(sp)]
        else:
            argv += ["--provider", provider]
        if prompt:
            argv.append(prompt)
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        e = {**os.environ, "HX_HOME": str(td / "home"), "HX_SANDBOX": "host",
             "TERM": "xterm-256color", **(env or {})}
        e.pop("NO_COLOR", None) if "NO_COLOR" not in (env or {}) else None
        p = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=e,
                             close_fds=True, start_new_session=True)
        os.close(slave)
        return cls(p, master, td / "home", ws)

    def _pump(self) -> None:
        import select
        while True:
            try:
                r, _, _ = select.select([self.master], [], [], 0.2)
            except (OSError, ValueError):
                return
            if not r:
                if self.p.poll() is not None:
                    return
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:
                self.raw.extend(chunk)
                if b"\x1b[6n" in chunk:
                    row, col = self.screen.cursor()
                    try:
                        os.write(self.master, f"\x1b[{min(row, ROWS - 1) + 1};{col + 1}R".encode())
                    except OSError:
                        pass
                try:
                    self.screen.feed(self._dec.decode(chunk))
                except vt.Unsupported as exc:
                    self.error = exc
                if self.first_prompt_at is None and "\nhx>" in "\n" + self.screen.text():
                    self.first_prompt_at = time.monotonic()

    def write(self, data: bytes) -> None:
        os.write(self.master, data)

    def type(self, text: str) -> None:
        self.write(text.encode())

    def text(self) -> str:
        with self.lock:
            return self.screen.text()

    def wait(self, pred, timeout: float = 20) -> float:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.error:
                raise self.error
            if pred(self.text()):
                return time.monotonic()
            time.sleep(0.01)
        raise AssertionError(f"timed out; screen:\n{self.text()[-2000:]}")

    def wait_for(self, needle: str, timeout: float = 20) -> float:
        return self.wait(lambda t: needle in t, timeout)

    def count(self, needle: str) -> int:
        return self.text().count(needle)

    def trace(self) -> Path | None:
        found = sorted(self.home.glob("projects/*/*.jsonl"))
        return found[-1] if found else None

    def close(self, timeout: float = 20) -> int:
        try:
            if self.p.poll() is None:
                self.write(CTRL_D)
            self.p.wait(timeout=timeout)
        except Exception:                                 # noqa: BLE001
            self.p.kill()
            self.p.wait()
        time.sleep(0.1)
        try:
            os.close(self.master)
        except OSError:
            pass
        return self.p.returncode
