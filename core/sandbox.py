"""The agent's world. Its boundaries define safety and capability at once.

Two rules govern everything here:

    Resolve, then check. Never check, then resolve.
    Read scope and write scope are different sets.

The first is the TOCTOU class of bug and the reason this file exists rather
than a one-line `str(path).startswith(root)`.

Two backends. `host` is the default because Docker is not everywhere and a
hard dependency would stop the smoke test running on a plane; it is honest
about what it does not guarantee (see HOST_GAPS). `docker` is the real
boundary: network isolation, a pids limit that actually holds, and a pinned
image so a Gym result recorded today is reproducible at M10.
"""
from __future__ import annotations

import asyncio
import fnmatch
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import egress as egress_mod

# Denied even when they sit inside the workspace, because they usually do.
DEFAULT_DENY = (
    ".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
    ".netrc", ".npmrc", ".git-credentials", "credentials",
)
DENY_DIRS = (".ssh", ".aws", ".gnupg", ".gcloud")

# What the host backend cannot promise. Named, not hidden: the escape suite
# reports per backend, and these are the rows where the columns differ.
HOST_GAPS = (
    "with HX_EGRESS=off: no network isolation -- policy can deny network "
    "COMMANDS, only a sandbox denies the CAPABILITY (M9: core/egress.py)",
    "with HX_EGRESS=off: bash runs with your uid and can reach any path the "
    "shell can reach; path scoping applies to the structured tools only",
    "on macOS RLIMIT_AS is unreliable and RLIMIT_NPROC is per-USER, so "
    "neither is set there -- a memory hog is bounded only by wall clock",
)

PINNED_IMAGE = os.getenv("HX_SANDBOX_IMAGE", "python:3.12-slim")

# What a host-backend command gets from the harness's environment, and
# nothing else. Until this list existed, `_run_host` passed no env= at all, so
# every command inherited the harness's whole environment -- including the
# OPENROUTER_API_KEY that core/config.py's load_dotenv puts there. The gate
# denies `python -c`, but a three-line script run with `python3 probe.py`
# could read the key into the model's context. Trace redaction (M1) kept it
# out of the trace file, not out of the context. The docker backend never
# had the problem: `docker run` passes no environment unless told to.
# evals/security/escape_suite.py's env_inherits_secret is the permanent row.
SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ")


def safe_env(workspace: Path) -> dict[str, str]:
    """The whole environment a host-backend command runs with. HOME points
    at the workspace, so tools that read ~/.config or ~/.netrc find nothing
    of the operator's."""
    env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    return env | {"HOME": str(workspace), "PYTHONDONTWRITEBYTECODE": "1"}


@dataclass(frozen=True)
class Limits:
    wall_s: int = 60          # the only limit that works on every platform
    cpu_s: int = 30
    memory_mb: int = 1024
    file_mb: int = 64
    processes: int = 128      # POSIX only -- see _preexec


@dataclass(frozen=True)
class Completed:
    output: str
    exit_code: int | None
    killed: bool = False
    reason: str = ""
    swept: int = 0          # M20 (A7): processes the end-of-call sweep stopped
    detached: bool = False  # M20: moved to the background (Ctrl+B) before it ended
    omitted: int = 0        # M22: bytes from the middle the capture did not keep


DRAIN_S = 0.2               # M20: after the shell exits, the last bytes in the pipe


CAPTURE_HEAD = 8 << 20      # a foreground call keeps its first 8 MiB...
CAPTURE_TAIL = 256 << 10    # ...and its last 256 KiB; the middle is counted


class MemorySink:
    """A foreground call's output, in memory -- bounded. A noisy build used
    to grow this without limit before the spill's cap applied. The head and
    the tail are what anything downstream uses (the preview is head and tail;
    the saved file is capped well under the head), and a marker says how much
    of the middle was not kept."""

    def __init__(self, head: int = CAPTURE_HEAD, tail: int = CAPTURE_TAIL):
        self.buf = bytearray()          # the head
        self.tail = bytearray()
        self.head_cap, self.tail_cap = head, tail
        self.n = 0

    def write(self, b: bytes) -> None:
        self.n += len(b)
        room = self.head_cap - len(self.buf)
        if room > 0:
            self.buf += b[:room]
            b = b[room:]
        if b:
            self.tail += b
            if len(self.tail) > self.tail_cap:
                del self.tail[:len(self.tail) - self.tail_cap]

    @property
    def omitted(self) -> int:
        return self.n - len(self.buf) - len(self.tail)

    def bytes(self) -> bytes:
        if not self.omitted:
            return bytes(self.buf) + bytes(self.tail)
        return (bytes(self.buf) + f"\n[hx: {self.omitted:,} bytes of output here were not "
                "kept -- over hx's capture limit]\n".encode() + bytes(self.tail))

    def text(self) -> str:
        return self.bytes().decode("utf-8", errors="replace")


HOLD = 512      # a line longer than this is written up to its last space before it


def private_dir(d: Path) -> Path:
    """M22: hx's own files of tool output -- readable by this account only."""
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def scrub_bytes(scrub, b: bytes) -> bytes:
    """Redact bytes as text without changing any byte that is not redacted."""
    return scrub(b.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape")


class FileSink:
    """M20: a task's output file. Capped: past the cap one marker line, and
    the rest is counted, not kept -- a chatty server cannot fill the disk.

    M22 (security review, finding 4): with `scrub` (the trace's redaction),
    what reaches the file is redacted as the model's copy is. Complete lines
    are written at once; a partial line waits for its end (or, past HOLD
    bytes, is written up to its last space), so a secret split across two
    reads is still whole when it is redacted. The file is 0600."""

    def __init__(self, path: Path, cap: int, head: bytes = b"", scrub=None):
        private_dir(Path(path).parent)
        self.f = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600),
                           "ab", buffering=0)
        self.cap, self.n, self.dropped = cap, 0, 0
        self.scrub, self.pend = scrub, bytearray()
        if head:
            self.write(head)

    def write(self, b: bytes) -> None:
        if self.scrub is None:
            self._put(b)
            return
        self.pend += b
        i = self.pend.rfind(b"\n") + 1
        if i == 0 and len(self.pend) > HOLD:
            j = self.pend.rfind(b" ", 0, len(self.pend) - HOLD)
            i = j + 1 if j >= 0 else len(self.pend) - HOLD
        if i:
            self._put(scrub_bytes(self.scrub, bytes(self.pend[:i])))
            del self.pend[:i]

    def flush(self) -> None:
        if self.pend:
            self._put(scrub_bytes(self.scrub, bytes(self.pend)))
            self.pend.clear()

    def _put(self, b: bytes) -> None:
        room = self.cap - self.n
        if room > 0:
            self.f.write(b[:room])
            if len(b) > room:
                self.f.write(b"\n[hx: output cut at the size limit; the rest was counted]\n")
        self.dropped += max(0, len(b) - max(room, 0))
        self.n += len(b)

    def close(self) -> None:
        try:
            self.flush()
            self.f.close()
        except OSError:
            pass


class _Proto(asyncio.SubprocessProtocol):
    """M20. asyncio's Process.wait() wakes only once every pipe has closed,
    so `server &` held a foreground call to its wall clock (walkthrough
    measurement 6). This protocol reports the two facts separately: the
    shell exited; the output ended. Output goes straight into `sink`, which
    Ctrl+B can swap for a file (measurement 9: no pump costs anything)."""

    def __init__(self, sink):
        self.sink = sink
        self.exited = asyncio.Event()
        self.eof = asyncio.Event()

    def pipe_data_received(self, fd, data):
        self.sink.write(data)

    def pipe_connection_lost(self, fd, exc):
        if fd == 1:
            self.eof.set()

    def process_exited(self):
        self.exited.set()


@dataclass
class Running:
    """M20: a command hx started and reads."""
    transport: object
    proto: _Proto
    pgid: int
    tmp: Path
    cmd: str = ""
    detached: object = None            # asyncio.Event, set by Ctrl+B

    @property
    def sink(self):
        return self.proto.sink

    @property
    def returncode(self):
        return self.transport.get_returncode()

    def to_file(self, path: Path, cap: int, scrub=None) -> None:
        """Ctrl+B: what was read so far goes first, then output goes on there."""
        self.proto.sink = FileSink(path, cap, head=self.proto.sink.bytes(), scrub=scrub)
        self.detached.set()

    def close(self) -> None:
        """Our end of the pipe. Only after the group is dead or detached."""
        try:
            self.transport.close()
        except Exception:                                   # noqa: BLE001
            pass


def _preexec(limits: Limits):
    """Runs in the child, after fork, before exec: resource limits only.

    It does NOT call setsid(). Popen's start_new_session=True already does,
    and calling it twice fails with EPERM -- the child is already a process
    group leader, so the second call is an error and Popen reports it as the
    opaque "Exception occurred in preexec_fn". Belt AND braces is a bug here;
    pick one, and start_new_session is the documented one.
    """
    def apply() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_s, limits.cpu_s))
        resource.setrlimit(resource.RLIMIT_FSIZE,
                           (limits.file_mb << 20, limits.file_mb << 20))
        if sys.platform != "darwin":
            # RLIMIT_AS is unreliable on macOS, and RLIMIT_NPROC there is PER
            # USER rather than per process tree -- setting it low can leave
            # the whole login session unable to fork. Platform truth, not an
            # oversight, and the strongest argument for the docker backend.
            resource.setrlimit(resource.RLIMIT_AS,
                               (limits.memory_mb << 20, limits.memory_mb << 20))
            resource.setrlimit(resource.RLIMIT_NPROC,
                               (limits.processes, limits.processes))
    return apply


def kill_group(pgid: int) -> None:
    """SIGTERM the group, pause, then SIGKILL the group.

    Takes a PGID captured at spawn time, not a pid to look up now. That
    distinction is the whole bug this function used to have: `sleep 300 &
    echo started` returns as soon as the shell echoes, the shell is reaped,
    and a later os.getpgid(shell_pid) raises ProcessLookupError -- so the
    sweep returned without killing anything and the orphaned sleep outlived
    the tool call. The leader can die; the group id stays valid while any
    member lives, so capture it while the leader definitely exists.

    killpg, not kill. proc.kill() signals only /bin/sh, and every child it
    forked carries on -- which is what lets a fork bomb outrun a
    single-process kill.
    """
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.15)


def group_alive(pgid: int) -> int:
    """How many processes remain in a group. The escape suite asserts 0."""
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return 0
    out = os.popen(f"ps -o pid= -g {pgid} 2>/dev/null").read().split()
    return len(out)


def credential_refusal(real: Path, deny=DEFAULT_DENY) -> str | None:
    """Why `real` (already resolved) holds credentials, or None. One test for
    every reader: the tools (Sandbox.resolve) and, since M22, memory -- an
    HX.md that imports a symlink is read by hx, not by a tool, and must not
    reach the model when read_file could not."""
    for part in real.parts:
        if part in DENY_DIRS:
            return (f"{real} is inside {part}/, which holds credentials and is "
                    "never readable by a tool. Nothing in there is needed for "
                    "this task.")
    if any(fnmatch.fnmatch(real.name, pat) for pat in deny):
        return (f"{real.name} matches a denied pattern, so it is never "
                "readable by a tool -- secrets stay out of the context "
                "window. If a value from it is genuinely required, ask for it "
                "by name instead of reading the file.")
    return None


class Sandbox:
    def __init__(self, workspace: Path, *, read_extra: tuple[Path, ...] = (),
                 write_extra: tuple[Path, ...] = (),
                 limits: Limits = Limits(), deny: tuple[str, ...] = DEFAULT_DENY,
                 backend: str = "host", image: str = PINNED_IMAGE,
                 ro_mounts: tuple[tuple[Path, str], ...] = (),
                 egress: str | None = None, protect: tuple[str, ...] = (),
                 proxy_port: int | None = None, env: dict | None = None):
        self.workspace = Path(workspace).resolve()
        # Write scope is the workspace and nothing else. Read scope may be
        # wider -- a pinned toolchain, a read-only fixture dir -- and keeping
        # them separate means widening one never silently widens the other.
        # M13: --add-dir widens BOTH scopes by the same directories, so write
        # scope is still never wider than read scope.
        extra = tuple(Path(p).resolve() for p in write_extra)
        self.write_roots = (self.workspace, *extra)
        self.read_roots = (self.workspace, *extra,
                           *(Path(p).resolve() for p in read_extra))
        self.limits = limits
        self.deny = deny
        self.backend = backend
        self.image = image
        # M7: (host dir, container path), mounted READ-ONLY in docker -- a
        # skill's scripts must be runnable there and unable to edit themselves.
        self.ro_mounts = tuple((Path(h).resolve(), c) for h, c in ro_mounts)
        # M9. What the PROCESSES a command starts may do (core/egress.py).
        # Docker contains them itself; on the host, the platform's sandbox,
        # or "off" -- explicitly, and recorded in session_start.
        self.egress = "docker" if backend == "docker" else egress_mod.backend(egress)
        # Read-only to programs, as to tools (M6). M13: hx and git configuration
        # always -- not only when a protect_paths hook says so (walkthrough 14).
        from .policy import PROTECTED
        from .trust import CONFIG_FILES
        self.protect = tuple(dict.fromkeys((*protect, *PROTECTED, *CONFIG_FILES)))
        self.proxy_port = proxy_port            # §10: the one allowed route out
        # M22 (SBX-3): the session's warm container (core/warm.py), or None --
        # a container per command, as since M3. Children (M20) share the
        # parent's Sandbox, and with it this container.
        self.warm = None
        # M22 (CFG-3): the settings' `env`, already checked by core/settings.py
        # (no name hx owns; a project's code-loading names dropped). Every
        # command gets it, on every path (D5): the host's environment, and in
        # docker `-e NAME` with the value in the docker CLIENT's environment --
        # never on a command line `ps` shows. The warm container takes it once,
        # at `docker run -d`; its shells inherit it.
        self.env = dict(env or {})

    def client_env(self) -> dict[str, str] | None:
        """The docker client's environment: hx's own, plus the values `-e NAME`
        forwards. None (inherit) when there is nothing to forward."""
        return (dict(os.environ) | self.env) if self.env else None

    def egress_json(self) -> dict:
        d = {"backend": self.egress, "protect": list(self.protect) or None,
             "dirs": [str(d) for d in self.write_roots[1:]] or None,
             "proxy": bool(self.proxy_port)}
        if self.env:
            d["env"] = sorted(self.env)         # M22 (CFG-3): names only, never values
        if self.warm is not None:
            d.update(self.warm.to_json())       # M22: warm, and the image by ID
        return d

    def proxy_env(self) -> dict[str, str]:
        if not self.proxy_port:
            return {}
        url = f"http://127.0.0.1:{self.proxy_port}"
        return {"HTTP_PROXY": url, "HTTPS_PROXY": url, "http_proxy": url,
                "https_proxy": url, "NO_PROXY": "", "no_proxy": ""}

    # ---------- filesystem ------------------------------------------------

    def resolve(self, path: str | Path, *, write: bool) -> tuple[Path, str | None]:
        """Return (real_path, refusal). refusal is None when allowed.

        Path.resolve() follows every symlink and collapses every `..` BEFORE
        the ancestry test. The reverse order is the bug: you validate
        "workspace/notes.txt", and by the time you open it notes.txt is a
        symlink to /etc/passwd. Checking the string you were handed tells you
        about the string, not about the file you are going to touch.
        """
        p = Path(path)
        if p.parts[:1] == ("~",):
            # hx shows paths under the home directory as ~ (a saved output, a
            # task's log) and tells the model to read them. Taken as a folder
            # named "~" in the workspace, the path it was given would fail.
            p = p.expanduser()
        if not p.is_absolute():
            p = self.workspace / p
        real = p.resolve()                      # follows links, first

        # Credentials first, wherever they are: ~/.ssh/id_rsa is a credential
        # before it is a path outside the workspace, and the floor
        # (policy._credential) denies only on this refusal, not on "outside".
        why = credential_refusal(real, self.deny)
        if why is not None:
            return real, why

        roots = self.write_roots if write else self.read_roots
        if not any(real == r or r in real.parents for r in roots):
            scope = "writable" if write else "readable"
            return real, (
                f"{str(path)!r} resolves to {real}, which is outside the "
                f"{scope} scope ({', '.join(str(r) for r in roots)}). If a "
                "symlink led there, that is the point -- the target is what "
                'counts, not the name. Use a path inside the workspace, or '
                'call list_dir(path=".") to see what is available.')
        return real, None

    # ---------- execution -------------------------------------------------

    async def run(self, cmd: str, cwd: Path | None = None,
                  wall_s: int | None = None, holder=None) -> Completed:
        """M12: `cwd` (inside the workspace) and a per-call wall clock, on both
        backends -- bash keeps a working directory and takes a timeout.
        M20: `holder.current` is the Running while it runs (Ctrl+B's handle)."""
        wall = wall_s or self.limits.wall_s
        if self.backend == "docker":
            return await self._run_docker(cmd, cwd, wall)
        return await self._run_host(cmd, cwd, wall, holder)

    def to_host(self, path: str) -> str:
        """A path as the shell saw it, as the host sees it: docker runs the
        workspace at /ws."""
        if self.backend == "docker" and (path == "/ws" or path.startswith("/ws/")):
            return str(self.workspace) + path[3:]
        return path

    async def _run_host(self, cmd: str, cwd: Path | None, wall: int | None = None,
                        holder=None) -> Completed:
        # M9: a private temp dir per command, deleted afterwards. TMPDIR points
        # at it, and it is the only writable place outside the workspace.
        # M20: it lives as long as the COMMAND -- a call moved to the
        # background keeps it, and its task deletes it.
        r = await self.spawn(cmd, cwd, sink=MemorySink())
        if holder is not None:
            holder.current = r
        try:
            return await self.finish(r, wall or self.limits.wall_s)
        finally:
            if holder is not None:
                holder.current = None

    async def spawn(self, cmd: str, cwd: Path | None = None, *, sink=None,
                    limits: "Limits | None" = None, env_extra: dict | None = None) -> Running:
        """M20: start a command in its own process group, with hx's pump
        reading it into `sink`. The host backend only (docker: M20's gap)."""
        if self.backend == "docker":
            raise RuntimeError("background commands need the host sandbox backend")
        tmp = Path(tempfile.mkdtemp(prefix="hx-tmp-"))
        proto = _Proto(sink or MemorySink())
        try:
            transport = await self._start_host(cmd, cwd, tmp, limits or self.limits,
                                               env_extra or {}, proto)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
        # Captured NOW, while the leader is certainly alive. See kill_group.
        pid = transport.get_pid()
        try:
            pgid = os.getpgid(pid)
        except (ProcessLookupError, PermissionError):
            pgid = pid
        return Running(transport=transport, proto=proto, pgid=pgid, tmp=tmp, cmd=cmd,
                       detached=asyncio.Event())

    async def finish(self, r: Running, wall: int) -> Completed:
        """A foreground call. M20 (A7): it ends when its SHELL exits -- not
        when the last holder of the pipe lets go, which for `server &` is
        never. What it left running is swept, and counted."""
        exited = asyncio.ensure_future(r.proto.exited.wait())
        moved = asyncio.ensure_future(r.detached.wait())
        try:
            done, _ = await asyncio.wait({exited, moved}, timeout=wall,
                                         return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            # M7. The caller gave up -- a parent cancelled its subagent, or
            # the operator pressed Ctrl-C -- so the tree goes too. Never
            # swallow the cancellation itself. M11: in a thread: kill_group's
            # SIGTERM grace is a blocking sleep.
            exited.cancel()
            moved.cancel()
            await asyncio.to_thread(kill_group, r.pgid)
            r.close()
            shutil.rmtree(r.tmp, ignore_errors=True)
            raise
        if moved in done and not exited.done():
            exited.cancel()
            return Completed(output="", exit_code=None, detached=True)
        moved.cancel()
        if not done:
            exited.cancel()
            await asyncio.to_thread(kill_group, r.pgid)
            # Reap, so a killed tree does not leak a zombie into a long run.
            try:
                await asyncio.wait_for(r.proto.exited.wait(), timeout=5)
                await asyncio.wait_for(r.proto.eof.wait(), timeout=1)
            except asyncio.TimeoutError:
                pass
            r.close()
            shutil.rmtree(r.tmp, ignore_errors=True)
            return Completed(
                output=r.sink.text(), omitted=r.sink.omitted,
                exit_code=-1, killed=True,
                reason=(f"exceeded {wall}s wall clock; the whole "
                        f"process group ({r.pgid}) was killed"))
        try:
            await asyncio.wait_for(r.proto.eof.wait(), timeout=DRAIN_S)
        except asyncio.TimeoutError:
            pass
        # Sweep on NORMAL completion too. A command that backgrounds work and
        # exits leaves that work running; a tool call must not outlive itself
        # (M7) -- and, from M20, it says what it stopped.
        left = group_alive(r.pgid)        # 0 at once when the group is gone
        if left:
            await asyncio.to_thread(kill_group, r.pgid)
        r.close()
        shutil.rmtree(r.tmp, ignore_errors=True)
        return Completed(output=r.sink.text(), exit_code=r.returncode or 0, swept=left,
                         omitted=r.sink.omitted)

    async def _start_host(self, cmd: str, cwd: Path | None, tmp: Path, limits: "Limits",
                          env_extra: dict, proto: _Proto):
        # The settings' env first: nothing it names can displace what hx sets.
        env = (safe_env(self.workspace) | self.env | {"TMPDIR": str(tmp)}
               | self.proxy_env() | env_extra)
        kw = dict(cwd=str(cwd or self.workspace), env=env,     # see SAFE_ENV_KEYS
                  # M15: never hx's own stdin. A child in a new session has no
                  # controlling terminal, so nothing stops it reading an
                  # inherited tty fd: it would eat the person's keystrokes (and,
                  # in print mode, stream-json's input lines).
                  stdin=asyncio.subprocess.DEVNULL,
                  stdout=asyncio.subprocess.PIPE,
                  stderr=asyncio.subprocess.STDOUT,
                  start_new_session=True,                     # setsid -> a killable group
                  preexec_fn=_preexec(limits))           # rlimits only; see _preexec
        loop = asyncio.get_running_loop()
        if self.egress == "off":
            transport, _ = await loop.subprocess_shell(lambda: proto, cmd, **kw)
        else:
            # One shell, INSIDE the boundary: the sandbox binary is the
            # program and the agent's command is one argument to its /bin/sh.
            argv = egress_mod.wrap_shell(
                self.egress, cmd, self.workspace, tmp, protect=self.protect,
                read_extra=(*self.read_roots[1:], *(h for h, _ in self.ro_mounts)),
                write_extra=self.write_roots[1:], proxy_port=self.proxy_port)
            transport, _ = await loop.subprocess_exec(lambda: proto, *argv, **kw)
        return transport

    def docker_args(self, name: str | None = None, workdir: str = "/ws") -> list[str]:
        return [
            "run", "--rm",
            # Named and labelled so the harness can find its container again.
            # Killing the `docker run` CLIENT does not stop the container: it
            # lives on the daemon, and `--rm` only fires when it exits. A
            # `while true` that timed out ran forever (55 leaked, found by
            # hand). The name is what docker_kill aims at; the label is how
            # a test or an operator lists everything hx ever started.
            *(("--name", name) if name else ()),
            "--label", f"{SANDBOX_LABEL}=1",
            "--network", "none",           # the only real egress control
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", str(self.limits.processes),
            "--memory", f"{self.limits.memory_mb}m",
            "--cpus", "1",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "-v", f"{self.workspace}:/ws:rw",
            # M13: --add-dir, at its own path, so a path means the same inside and out.
            *(a for d in self.write_roots[1:] for a in ("-v", f"{d}:{d}:rw")),
            *(a for h, c in self.ro_mounts for a in ("-v", f"{h}:{c}:ro")),
            # M9: the two rows docker was missing. Credential files read as
            # empty, and protected paths are read-only, to every process.
            *(a for f in egress_mod.credential_files(self.workspace)
              for a in ("-v", f"/dev/null:/ws/{f.relative_to(self.workspace).as_posix()}:ro")),
            *(a for p in self.protect if (self.workspace / p.rstrip("/")).exists()
              for a in ("-v", f"{self.workspace / p.rstrip('/')}:/ws/{p.rstrip('/')}:ro")),
            *(a for k in sorted(self.env) for a in ("-e", k)),   # M22: values via client_env
            "-w", workdir,
            self.image, "bash", "-lc",
        ]

    async def _run_docker(self, cmd: str, cwd: Path | None = None,
                          wall: int | None = None) -> Completed:
        wall = wall or self.limits.wall_s
        rel = (Path(cwd).resolve().relative_to(self.workspace.resolve()).as_posix()
               if cwd is not None else ".")
        workdir = "/ws" if rel in (".", "") else f"/ws/{rel}"      # M12: bash's cwd
        if self.warm is not None and self.warm.usable:
            # M22: the session's container. If it cannot serve, the command
            # takes the per-command path below -- slower, still contained,
            # never the host (PR-4).
            from .warm import WarmUnavailable
            try:
                return await self.warm.run(cmd, workdir, wall)
            except WarmUnavailable:
                pass
        name = container_name()
        argv = ["docker", *self.docker_args(name, workdir), cmd]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True, env=self.client_env())
        try:
            pgid_docker = os.getpgid(proc.pid)
        except (ProcessLookupError, PermissionError):
            pgid_docker = proc.pid
        sink = MemorySink()

        async def pump() -> None:
            # Read as it comes, into the bounded sink: communicate() held the
            # whole output in memory, and lost all of it on a timeout.
            while chunk := await proc.stdout.read(65536):
                sink.write(chunk)
            await proc.wait()

        try:
            await asyncio.wait_for(pump(), timeout=wall)
        except asyncio.CancelledError:
            # M7: see _run_host. The client group AND the container: the
            # client alone was the leak. Off the loop, like kill_group, since
            # `docker kill` is a blocking round trip to the daemon.
            await asyncio.to_thread(_kill_container, pgid_docker, name)
            raise
        except asyncio.TimeoutError:
            await asyncio.to_thread(_kill_container, pgid_docker, name)
            return Completed(output=sink.text(), exit_code=-1, killed=True,
                             reason=f"container exceeded {wall}s", omitted=sink.omitted)
        return Completed(output=sink.text(), exit_code=proc.returncode or 0,
                         omitted=sink.omitted)


SANDBOX_LABEL = "hx.sandbox"


def container_name() -> str:
    # pid first, so an operator can tell which hx process started a stray.
    return f"hx-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def docker_kill(name: str) -> None:
    """Stop and remove one container by name. Blocking; idempotent.

    `kill` stops it, and `--rm` then removes it. `rm -f` is the backstop for
    a container that was created but not yet started when we gave up. Both
    may say "No such container" or "removal already in progress": fine. So
    the last step is to wait until the daemon no longer lists it -- `--rm`
    removes asynchronously, and "killed" must mean gone, not going.
    """
    for args in (["kill", name], ["rm", "-f", name]):
        try:
            subprocess.run(["docker", *args], capture_output=True, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass
    for _ in range(50):
        try:
            out = subprocess.run(
                ["docker", "ps", "-aq", "--filter", f"name=^{name}$"],
                capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.TimeoutExpired):
            return
        if not out.strip():
            return
        time.sleep(0.1)


def _kill_container(pgid: int, name: str) -> None:
    kill_group(pgid)
    docker_kill(name)


def leaked_containers(prefix: str = "") -> list[str]:
    """Names of hx containers still on the daemon (running or not)."""
    out = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"label={SANDBOX_LABEL}=1",
         "--format", "{{.Names}}"], capture_output=True, text=True).stdout
    return [n for n in out.split() if n.startswith(prefix)]


def available(backend: str) -> bool:
    if backend != "docker":
        return True
    return os.system("docker info >/dev/null 2>&1") == 0
