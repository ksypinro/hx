"""M12 -- the CLI's own test bed (spec OBS-2).

A Bed is a temporary world: an HX_HOME, a workspace with the files you give
it, and a script for the scripted provider (core/scripted.py). run() starts a
real `hx -p` process in it and returns what the process did: exit code,
stdout parsed line by line, stderr, the result, and the trace. start() returns
the process unfinished, for signals and streams. Every JSON object any Bed
ever read is kept in Bed.seen, so one test can validate them all against the
committed schemas (evals/schemas/).

Everything but the model is real: the argument parser, the session, the
policy gate, the sandbox, the trace, the signal handlers. One run is one
Python process with no SDK import and no network.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HX = ROOT / "hx.py"


@dataclass
class Run:
    code: int
    stdout: str
    stderr: str
    lines: list            # each stdout line parsed as JSON; empty for text output
    result: dict | None    # the last line, when it is a result
    trace: Path | None

    def of(self, *kinds: str) -> list[dict]:
        return [x for x in self.lines if isinstance(x, dict) and x.get("type") in kinds]


def _json_out(args) -> bool:
    a = list(args)
    return ("--output-format" in a
            and a[a.index("--output-format") + 1] in ("json", "stream-json"))


class Bed:
    seen: list = []        # every JSON object any run wrote, for the schema test

    def __init__(self, files: dict | None = None, script: list | None = None):
        self.home = Path(tempfile.mkdtemp(prefix="hx-bed-"))
        self.ws = self.home / "ws"
        self.ws.mkdir()
        for rel, text in (files or {}).items():
            (self.ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.ws / rel).write_text(text)
        self.script = self.home / "script.json"
        self.script.write_text(json.dumps({"turns": script or [{"text": "ok"}]}))
        self.extra_env: dict = {}

    def argv(self, *args) -> list[str]:
        # A test's own --provider/--model come later and win (argparse: last).
        return [sys.executable, "-I", str(HX), "--workspace", str(self.ws),
                "--provider", "script", "--model", str(self.script), *args]

    def env(self) -> dict:
        return {**os.environ, "HX_HOME": str(self.home), "HX_SANDBOX": "host",
                **self.extra_env}

    def components(self, edit) -> None:
        """A private copy of the operator configuration, changed by `edit(root)`
        and sealed as an approved edit would be -- the repository's own
        components are never touched."""
        from evolve import guard
        root = self.home / "components"
        shutil.copytree(ROOT / "evolve" / "components", root)
        edit(root)
        guard.seal(root)
        self.extra_env["HX_COMPONENTS"] = str(root)

    def run(self, *args, stdin: str | None = None, timeout: float = 60) -> Run:
        # No input means /dev/null, never this process's stdin: an inherited
        # pipe that never closes is exactly the case HX_STDIN_WAIT exists for.
        io = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
        p = subprocess.run(self.argv(*args), capture_output=True, text=True,
                           env=self.env(), timeout=timeout, **io)
        return _read(p.returncode, p.stdout, p.stderr, _json_out(args))

    def start(self, *args) -> "Proc":
        p = subprocess.Popen(self.argv(*args), stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, env=self.env())
        proc = Proc(p, _json_out(args))
        a = list(args)
        if not ("--input-format" in a and a[a.index("--input-format") + 1] == "stream-json"):
            proc.close_stdin()             # text input: EOF now, not HX_STDIN_WAIT later
        return proc

    @classmethod
    def everything_written(cls) -> list:
        return list(cls.seen)


class Proc:
    """A running hx: read its lines as they arrive, write lines to it, signal
    it, then finish() for the same Run that run() returns."""

    def __init__(self, p: subprocess.Popen, parse: bool):
        self.p, self.parse = p, parse
        self.out: list[str] = []
        self.err: list[str] = []
        self._q: queue.Queue = queue.Queue()
        self._readers = [threading.Thread(target=self._pump, args=(p.stdout, self.out, True),
                                          daemon=True),
                         threading.Thread(target=self._pump, args=(p.stderr, self.err, False),
                                          daemon=True)]
        for t in self._readers:
            t.start()

    def _pump(self, stream, into: list, signal_lines: bool) -> None:
        for line in stream:
            into.append(line)
            if signal_lines:
                self._q.put(line)
        if signal_lines:
            self._q.put(None)

    def wait_for(self, pred, timeout: float = 20) -> dict:
        """The first stdout object, from now on, for which pred(obj) holds."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"timed out waiting; stderr: {''.join(self.err)[-500:]}")
            try:
                line = self._q.get(timeout=left)
            except queue.Empty:
                continue
            if line is None:
                raise AssertionError(f"hx exited first; stderr: {''.join(self.err)[-500:]}")
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if pred(obj):
                return obj

    def send(self, obj) -> None:
        self.p.stdin.write((obj if isinstance(obj, str) else json.dumps(obj)) + "\n")
        self.p.stdin.flush()

    def close_stdin(self) -> None:
        if not self.p.stdin.closed:
            self.p.stdin.close()

    def signal(self, sig) -> None:
        self.p.send_signal(sig)

    def finish(self, timeout: float = 30) -> Run:
        try:
            self.p.wait(timeout=timeout)
        finally:
            if self.p.poll() is None:
                self.p.kill()
                self.p.wait()
        for t in self._readers:
            t.join(timeout=5)
        try:
            self.close_stdin()
        except BrokenPipeError:
            pass
        return _read(self.p.returncode, "".join(self.out), "".join(self.err), self.parse)


def _read(code: int, stdout: str, stderr: str, parse: bool) -> Run:
    lines = []
    if parse:
        for raw in stdout.splitlines():
            obj = json.loads(raw)              # stdout is the contract: every line parses
            lines.append(obj)
            Bed.seen.append(obj)
    res = lines[-1] if lines and lines[-1].get("type") == "result" else None
    trace = Path(res["trace"]).expanduser() if res and res.get("trace") else None
    return Run(code, stdout, stderr, lines, res, trace)


def survivors(marker: str) -> list[int]:
    """Processes whose command line contains `marker`, other than pgrep."""
    p = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
    return [int(x) for x in p.stdout.split() if int(x) != os.getpid()]


def kill_survivors(marker: str) -> None:
    for pid in survivors(marker):
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass
