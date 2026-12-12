"""M22 -- one container per session, a shell inside it (spec SBX-3, NFR-2, TOOL-2;
walkthrough M22 section 11; Book 1.6 section 07, ephemerality against persistence;
rules D5 and D6).

Since M3 the Docker backend started a container per command: clean every time,
cleanup implicit, and 372 ms a command (section 05.1). SBX-3 asks for the other
side of the trade -- one container per session, ~71 ms a command -- and section
05.2 measured what that side costs in safety: whatever a command leaves running
is still there for the next. This module buys the speed and pays the safety
back explicitly:

  same flags     the container starts from Sandbox.docker_args with --rm taken
                 out and -d --init put in; a test allows exactly that difference
  launch only    every command runs as `setsid bash -lc CMD` in a fresh process,
                 in the working directory the tool layer gives it -- export,
                 source and functions do not carry over, exactly as on the host
                 and in a container per command (D5)
  framed         output ends with `END <nonce> <rc>`; the command text travels
                 as base64; the nonce is never in the command's environment
  cancel inside  Esc and timeouts run `docker exec C kill -KILL -- -PGID`, a
                 control exec -- killing the docker CLIENT does nothing to the
                 command (05.2a)
  the sweep      when a command ends and no other is running, every process but
                 pid 1, the main `sleep infinity` and the shells is killed (D6)
  never host     a shell that dies is restarted once (sandbox_shell_restarted);
                 a second failure drops the session to a container per command
                 (sandbox_fallback) -- slower, still contained, never the host
  pinned         the image is run by its ID, recorded in session_start

Parallel children (M20) borrow this container, each through its own shell from
a small pool; that is why the sweep waits until the container is idle.
"""
from __future__ import annotations

import asyncio
import base64
import os
import secrets
import subprocess
import time
from pathlib import Path

WARM_LABEL = "hx.warm"
PID_LABEL = "hx.pid"
END_WAIT_S = 2.0            # after a kill: an END must follow, or the shell is wedged
START_TIMEOUT_S = 30.0

# Sent once to each shell. Builtins only in the sweep, so it starts no process
# it would then have to spare. (The first draft forked a `cat` per process.)
PRELUDE = r"""
set +m
read -r -a KEEP < /proc/1/task/1/children
mkdir -p /tmp/hx; echo $$ >> /tmp/hx/shells
__hx_sweep() {
  local b p shells n=0
  for b in /tmp/hx/busy.*; do [ -e "$b" ] && return; done
  mapfile -t shells < /tmp/hx/shells
  for p in /proc/[0-9]*; do
    p=${p##*/}
    case " 1 ${KEEP[*]} ${shells[*]} $BASHPID " in *" $p "*) ;; *) kill -9 "$p" 2>/dev/null && n=$((n+1)) ;; esac
  done
  SWEPT=$n
}
__hx_run() {
  local n=$1 d=$2 c rc
  SWEPT=0
  c=$(printf %s "$3" | base64 -d)
  : > /tmp/hx/busy.$n
  ( cd "$d" || exit 97; exec setsid bash -lc "$c" ) </dev/null 2>&1 &
  echo "PID $n $!" >&2
  wait $!; rc=$?
  rm -f /tmp/hx/busy.$n
  __hx_sweep
  printf '\nEND %s %d %d\n' "$n" "$rc" "$SWEPT"
}
echo READY
"""


class WarmUnavailable(RuntimeError):
    """The warm path cannot serve; the caller uses a container per command."""


def warm_args(docker_args: list[str], name: str, image_id: str, session_id: str) -> list[str]:
    """`docker run` for the warm container: the per-command flags, minus --rm,
    plus -d --init, the labels, the pinned image and `sleep infinity`. The
    per-command list ends with IMAGE bash -lc."""
    assert docker_args[0] == "run" and docker_args[-2:] == ["bash", "-lc"], docker_args
    base = [a for a in docker_args[1:-3] if a != "--rm"]
    if "--name" in base:
        i = base.index("--name")
        del base[i:i + 2]
    return ["run", "-d", "--init", "--name", name,
            "--label", f"{WARM_LABEL}=1", "--label", f"{PID_LABEL}={os.getpid()}",
            "--label", f"hx.session={session_id}", *base, image_id, "sleep", "infinity"]


def image_id(image: str) -> str | None:
    try:
        r = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def reap_orphans() -> list[str]:
    """At start-up: warm containers whose hx process is gone. Blocking."""
    try:
        out = subprocess.run(["docker", "ps", "-a", "--filter", f"label={WARM_LABEL}=1",
                              "--format", "{{.Names}} {{.Label \"" + PID_LABEL + "\"}}"],
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    gone = []
    for line in out.splitlines():
        name, _, pid = line.partition(" ")
        if not pid.strip().isdigit() or _alive(int(pid)):
            continue
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
        gone.append(name)
    return gone


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class Shell:
    """One `docker exec -i C bash` reading framed commands on stdin."""

    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc
        self.buf = bytearray()          # unread, possibly holding the END line
        self.out = None                 # the running command's output so far (bounded)
        self.err = bytearray()
        self.pid_seen: dict[str, int] = {}
        self.err_task = asyncio.create_task(self._pump_err())

    async def _pump_err(self) -> None:
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            parts = line.decode(errors="replace").split()
            if len(parts) == 3 and parts[0] == "PID" and parts[2].isdigit():
                self.pid_seen[parts[1]] = int(parts[2])
            else:
                self.err += line

    @property
    def alive(self) -> bool:
        return self.proc.returncode is None

    async def pid_of(self, nonce: str, timeout: float = 5.0) -> int | None:
        end = time.monotonic() + timeout
        while nonce not in self.pid_seen and time.monotonic() < end and self.alive:
            await asyncio.sleep(0.002)
        return self.pid_seen.get(nonce)

    async def until_end(self, nonce: str) -> tuple[str, int, int]:
        """Read stdout until `\\nEND nonce rc swept\\n`; return (output, rc, swept)."""
        from .sandbox import MemorySink
        mark = f"\nEND {nonce} ".encode()
        self.out = MemorySink()
        while True:
            i = self.buf.find(mark)
            if i >= 0:
                j = self.buf.find(b"\n", i + len(mark))
                if j >= 0:
                    rc, _, swept = self.buf[i + len(mark):j].decode().partition(" ")
                    self.out.write(bytes(self.buf[:i]))
                    del self.buf[:j + 1]
                    return self.out.text(), int(rc), int(swept or 0)
            elif len(self.buf) > len(mark):
                # Bounded: everything but a possible start of the END line
                # goes into the capped sink as it arrives.
                cut = len(self.buf) - len(mark)
                self.out.write(bytes(self.buf[:cut]))
                del self.buf[:cut]
            chunk = await self.proc.stdout.read(65536)
            if not chunk:
                raise WarmUnavailable("the shell exited")
            self.buf += chunk

    def partial(self) -> str:
        head = self.out.bytes() if self.out is not None else b""
        return (head + bytes(self.buf)).decode("utf-8", errors="replace")

    async def kill(self) -> None:
        if self.alive:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(self.proc.wait(), 5)
        except asyncio.TimeoutError:
            pass
        self.err_task.cancel()


class WarmContainer:
    """One container for one session. start() returns at once (D7); the first
    command waits for it. run() has the same result type as every backend."""

    MAX_SHELLS = 6                       # the parent plus M20's parallel readers

    def __init__(self, box, session_id: str, emit=None):
        self.box = box
        self.sid = session_id
        self.name = f"hx-{os.getpid()}-w{session_id[-8:]}".replace("_", "-")
        self.emit = emit or (lambda *a, **k: None)
        self.ready: asyncio.Task | None = None
        self.image_id: str | None = None
        self.idle: list[Shell] = []
        self.shells = 0
        self.restarts = 0
        self.failed: str | None = None   # set: every command takes the per-command path
        self.closed = False
        self.commands = 0
        self.overhead_ms: list[float] = []
        self._image_known = asyncio.Event()

    # ---------- life ------------------------------------------------------------

    def start(self) -> None:
        self.ready = asyncio.get_running_loop().create_task(self._start())

    async def _start(self) -> None:
        t0 = time.perf_counter()
        # A crashed hx's warm containers: removed beside this start, never in its way.
        self.reaper = asyncio.get_running_loop().create_task(asyncio.to_thread(reap_orphans))
        try:
            iid = await asyncio.to_thread(image_id, self.box.image)
        finally:
            self.image_id = locals().get("iid")
            self._image_known.set()
        if iid is None:
            self._fail(f"the image {self.box.image} is not present locally")
            return
        argv = ["docker", *warm_args(self.box.docker_args(), self.name, iid, self.sid)]
        try:
            p = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                start_new_session=True, env=self.box.client_env())   # CFG-3: -e NAME
            out, err = await asyncio.wait_for(p.communicate(), START_TIMEOUT_S)
        except (OSError, asyncio.TimeoutError) as exc:
            self._fail(f"docker run failed: {exc}")
            return
        if p.returncode != 0:
            self._fail(f"docker run failed: {err.decode(errors='replace').strip()[-200:]}")
            return
        try:
            self.idle.append(await self._shell())
        except WarmUnavailable as exc:
            self._fail(str(exc))
            return
        self.start_ms = round((time.perf_counter() - t0) * 1000)

    async def _shell(self) -> Shell:
        p = await asyncio.create_subprocess_exec(
            "docker", "exec", "-i", "-w", "/ws", self.name, "bash", "--noprofile", "--norc",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True)
        sh = Shell(p)
        p.stdin.write(PRELUDE.encode())
        await p.stdin.drain()
        try:
            line = await asyncio.wait_for(p.stdout.readline(), START_TIMEOUT_S)
        except asyncio.TimeoutError:
            line = b""
        if line.strip() != b"READY":
            await sh.kill()
            raise WarmUnavailable(f"the shell did not start ({bytes(sh.err).decode(errors='replace')[-200:]})")
        self.shells += 1
        return sh

    async def known(self, timeout: float = 15.0) -> None:
        """Until the image ID is known (or the start failed) -- what
        session_start records. The prompt never waits for this; the first
        message does, once."""
        try:
            await asyncio.wait_for(self._image_known.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    def _fail(self, why: str) -> None:
        if self.failed is None:
            self.failed = why
            self.emit("sandbox_fallback", reason=why, to="docker per command")

    async def close(self) -> None:
        """docker rm -f: takes every process with it. Idempotent."""
        if self.closed:
            return
        self.closed = True
        if self.ready is not None and not self.ready.done():
            # Never cancel a start: `docker run -d` would go on without us and
            # create the container after the rm -f below (found by the D-Gym:
            # a session that ended before its first bash call leaked one).
            try:
                await asyncio.wait_for(asyncio.shield(self.ready), START_TIMEOUT_S)
            except BaseException:            # noqa: BLE001 -- closing anyway
                pass
        reaper = getattr(self, "reaper", None)
        if reaper is not None:
            try:
                await asyncio.wait_for(asyncio.shield(reaper), 15)
            except BaseException:            # noqa: BLE001 -- closing anyway
                pass
        for sh in self.idle:
            await sh.kill()
        self.idle.clear()
        from .sandbox import docker_kill
        await asyncio.to_thread(docker_kill, self.name)

    # ---------- commands --------------------------------------------------------

    @property
    def usable(self) -> bool:
        return self.failed is None and not self.closed

    async def _acquire(self) -> Shell:
        while self.idle:
            sh = self.idle.pop()
            if sh.alive:
                return sh
            await sh.kill()
        return await self._shell()

    async def run(self, cmd: str, workdir: str, wall: int):
        """Completed, or WarmUnavailable when the per-command path must take over."""
        from .sandbox import Completed
        if self.ready is not None:
            await asyncio.shield(self.ready)
        if not self.usable:
            raise WarmUnavailable(self.failed or "closed")
        t0 = time.perf_counter()
        try:
            sh = await self._acquire()
        except WarmUnavailable as exc:
            self._restart_failed(str(exc))
            raise
        nonce = secrets.token_hex(16)
        line = f"__hx_run {nonce} {workdir} {base64.b64encode(cmd.encode()).decode()}\n"
        try:
            sh.proc.stdin.write(line.encode())
            await sh.proc.stdin.drain()
        except (ConnectionError, RuntimeError) as exc:
            await self._lost(sh, f"the shell stopped reading: {exc}")
            return await self.run(cmd, workdir, wall)
        try:
            out, rc, swept = await asyncio.wait_for(sh.until_end(nonce), timeout=wall)
        except asyncio.TimeoutError:
            partial = sh.partial()
            await self._cancel(sh, nonce)
            return Completed(output=partial, exit_code=-1, killed=True,
                             reason=f"command exceeded {wall}s")
        except asyncio.CancelledError:
            await asyncio.shield(self._cancel(sh, nonce))
            raise
        except WarmUnavailable:
            partial = sh.partial()
            await self._lost(sh, "the shell exited during a command")
            return Completed(output=partial, exit_code=-1, killed=True,
                             reason="the sandbox shell exited (restarted)")
        self.idle.append(sh)
        self.commands += 1
        self.overhead_ms.append((time.perf_counter() - t0) * 1000)
        return Completed(output=out, exit_code=rc, swept=swept,
                         omitted=sh.out.omitted if sh.out is not None else 0)

    async def _cancel(self, sh: Shell, nonce: str) -> None:
        """Kill the command's group INSIDE the container, then expect END."""
        pid = await sh.pid_of(nonce, timeout=1.0)
        if pid:
            # bash's builtin kill: a slim image has no procps (no /bin/kill, no ps)
            await self.control("bash", "-c", f"kill -KILL -- -{int(pid)}")
        try:
            await asyncio.wait_for(sh.until_end(nonce), END_WAIT_S)
            self.idle.append(sh)
        except (asyncio.TimeoutError, WarmUnavailable):
            await self._lost(sh, "no END after a kill: the shell was wedged")

    async def control(self, *argv: str) -> int:
        """A short exec beside the shells (kill, ps). Never the client."""
        p = await asyncio.create_subprocess_exec(
            "docker", "exec", self.name, *argv, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        try:
            return await asyncio.wait_for(p.wait(), 10)
        except asyncio.TimeoutError:
            p.kill()
            return -1

    async def _lost(self, sh: Shell, why: str) -> None:
        await sh.kill()
        self.shells -= 1
        self.restarts += 1
        if self.restarts > 1 and not self.idle:
            self._fail(f"the sandbox shell failed twice ({why})")
            return
        try:
            self.idle.append(await self._shell())
            self.emit("sandbox_shell_restarted", reason=why, restarts=self.restarts)
        except WarmUnavailable as exc:
            self._restart_failed(str(exc))

    def _restart_failed(self, why: str) -> None:
        self._fail(f"the sandbox shell could not be restarted ({why})")

    def to_json(self) -> dict:
        return {"warm": True, "image_id": self.image_id}
