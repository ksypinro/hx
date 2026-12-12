"""M9 -- what a command's PROCESSES may do, enforced by the operating system.

The gate (M3) decides about calls. A call it allows -- `python3 -m unittest`,
`make`, `python3 setup.py` -- starts a program whose behaviour the gate cannot
see. This module bounds the program: no network, no DNS, no writes outside
the workspace and a per-command temp dir, no reads of the operator's home or
of credential files, and protected paths (tests/, .hx/) read-only.

Measured before the build (M9 walkthrough §08): on the host backend, test
code in tests/__init__.py read .env, POSTed it to a listener and wrote a copy
outside the workspace, while the agent had made no mistake -- running the
tests was its task.

Backends, chosen by HX_EGRESS:
  seatbelt   macOS sandbox-exec. Measured.
  bwrap      Linux bubblewrap. Written, NOT measured: the pilot ran on macOS;
             evals/security/escape_suite.py's egress rows are its acceptance test.
  off        no containment. Allowed, never silent: session_start records it.
Unset, the platform's mechanism is used, and if there is none the harness
refuses to start a command (EgressUnavailable) rather than run uncontained.

Seatbelt applies the LAST rule that matches, so the profile runs from
general to specific: allow; deny each class; re-allow the scope; deny the
exceptions inside the scope (credential files, protected paths).
"""
from __future__ import annotations

import fnmatch
import re
import json
import os
import shlex
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

BACKENDS = ("seatbelt", "bwrap", "off")

# The same names core/sandbox.py denies to read_file (DEFAULT_DENY, DENY_DIRS),
# now denied to programs. Kept here as regexes for Seatbelt and as globs for
# the bind-mount backends; test_egress.py checks the two lists agree.
CREDENTIAL_GLOBS = (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
                    ".netrc", ".npmrc", ".git-credentials", "credentials")
CREDENTIAL_DIRS = (".ssh", ".aws", ".gnupg", ".gcloud")
CREDENTIAL_RX = (r"/\.env$", r"/\.env\.[^/]*$", r"\.pem$", r"\.key$", r"/id_rsa[^/]*$",
                 r"/id_ed25519[^/]*$", r"/\.netrc$", r"/\.npmrc$", r"/\.git-credentials$",
                 r"/credentials$", r"/\.ssh/", r"/\.aws/", r"/\.gnupg/", r"/\.gcloud/")

# Devices a shell and Python need to write. /dev/null for every `2>/dev/null`;
# /dev/fd for bash process substitution; /dev/dtracehelper is opened by
# Python at start-up on macOS and warns when denied.
DEVICES = ('(literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty") '
           '(literal "/dev/dtracehelper") (regex #"^/dev/fd/")')


class EgressUnavailable(RuntimeError):
    pass


def backend(want: str | None = None) -> str:
    """The containment mechanism for host commands. Never silently none: an
    unattended run without containment must be a decision someone wrote
    down (HX_EGRESS=off), and session_start records it."""
    want = (want if want is not None else os.getenv("HX_EGRESS", "")).strip().lower()
    if want:
        if want not in BACKENDS:
            raise EgressUnavailable(f"HX_EGRESS={want!r}: expected one of {BACKENDS}")
        if want == "seatbelt" and not shutil.which("sandbox-exec"):
            raise EgressUnavailable("HX_EGRESS=seatbelt but sandbox-exec is not on PATH")
        if want == "bwrap" and not shutil.which("bwrap"):
            raise EgressUnavailable("HX_EGRESS=bwrap but bwrap is not installed")
        return want
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "seatbelt"
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    raise EgressUnavailable(
        "no sandbox for host commands: install bubblewrap, use HX_SANDBOX=docker, "
        "or set HX_EGRESS=off to run without egress control, on the record")


def is_credential(name: str) -> bool:
    return any(fnmatch.fnmatch(name, g) for g in CREDENTIAL_GLOBS)


def credential_files(ws: Path, limit: int = 200) -> list[Path]:
    """Credential files inside the workspace, for the bind-mount backends
    (Seatbelt matches by regex and needs no list). Skips .git; bounded, so a
    huge tree cannot make every command slow."""
    out: list[Path] = []
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            if is_credential(f) or any(p in CREDENTIAL_DIRS for p in Path(root).parts):
                out.append(Path(root) / f)
                if len(out) >= limit:
                    return out
    return out


def _q(p) -> str:
    return str(p).replace("\\", "\\\\").replace('"', '\\"')


def seatbelt_profile(ws: Path, tmp: Path, *, protect=(), read_extra=(), write_extra=(),
                     proxy_port: int | None = None, ws_write: bool = True) -> str:
    """The whole policy, as text. Reads of the home directory are denied as
    file-read-DATA, not file-read*: path lookups (stat) through the home must
    keep working, or a workspace under ~ breaks before the first command runs.
    Listing a directory is a data read, so `ls ~` is still refused.

    Seatbelt resolves a specific operation before a wildcard one, whatever
    the order: `(deny file-read-data X)` beats a later `(allow file-read* Y)`
    for paths in both. So the re-allow names file-read-data too -- with
    file-read* a workspace under ~ could not read its own files (measured).

    M21: `ws_write=False` leaves the workspace out of the writable set -- an
    MCP server reads the workspace and writes only its own state (section
    13). Every other caller keeps the default, so bash's profile is
    byte-identical."""
    home = Path.home().resolve()
    ws, tmp = Path(ws).resolve(), Path(tmp).resolve()
    extra = " ".join(f'(subpath "{_q(Path(p).resolve())}")' for p in (*read_extra, *write_extra))
    wextra = " ".join(f'(subpath "{_q(Path(p).resolve())}")' for p in write_extra)   # M13
    rx = " ".join(f'(regex #"{r}")' for r in CREDENTIAL_RX)
    ro = "\n".join(f'(deny file-write* (subpath "{_q(ws / p.rstrip("/"))}"))'
                   for p in protect)
    net = (f'(allow network-outbound (remote ip "localhost:{int(proxy_port)}"))'
           if proxy_port else "")
    ws_w = f'(subpath "{_q(ws)}") ' if ws_write else ""
    return f"""(version 1)
(allow default)
(deny network*)
{net}
(deny file-write*)
(allow file-write* {ws_w}(subpath "{_q(tmp)}") {wextra} {DEVICES})
(deny file-read-data (subpath "{_q(home)}"))
(allow file-read-data (subpath "{_q(ws)}") (subpath "{_q(tmp)}") {extra})
(deny file-read-data {rx})
{ro}
"""


def bwrap_argv(argv: list[str], ws: Path, tmp: Path, *, protect=(), read_extra=(),
               write_extra=(), proxy_port: int | None = None,
               ws_write: bool = True) -> list[str]:
    """bubblewrap. A fresh network namespace has only loopback: no route out,
    no resolver. The home is hidden behind a tmpfs; credential files and
    protected paths are bind-mounted over. NOT MEASURED (see module doc).
    A proxy on the host's loopback is unreachable from a new namespace; the
    allowlist needs a Unix socket bound in and bridged, which is not built."""
    home = Path.home().resolve()
    ws, tmp = Path(ws).resolve(), Path(tmp).resolve()
    out = ["bwrap", "--unshare-net", "--unshare-pid", "--die-with-parent",
           "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
           "--tmpfs", str(home), "--tmpfs", "/tmp",
           "--bind" if ws_write else "--ro-bind", str(ws), str(ws),
           "--bind", str(tmp), str(tmp)]
    for p in read_extra:
        p = Path(p).resolve()
        out += ["--ro-bind", str(p), str(p)]
    for p in write_extra:                                       # M13: --add-dir
        p = Path(p).resolve()
        out += ["--bind", str(p), str(p)]
    for f in credential_files(ws):
        out += ["--ro-bind", "/dev/null", str(f)]
    for p in protect:
        q = ws / p.rstrip("/")
        if q.exists():
            out += ["--ro-bind", str(q), str(q)]
    return out + ["--chdir", str(ws), *argv]


def wrap_argv(kind: str, argv: list[str], ws: Path, tmp: Path, **kw) -> list[str]:
    if kind == "off":
        return list(argv)
    if kind == "seatbelt":
        return ["sandbox-exec", "-p", seatbelt_profile(ws, tmp, **kw), *argv]
    if kind == "bwrap":
        return bwrap_argv(list(argv), ws, tmp, **kw)
    raise EgressUnavailable(f"unknown egress backend {kind!r}")


def wrap_shell(kind: str, cmd: str, ws: Path, tmp: Path, **kw) -> list[str]:
    """A shell command, contained. /bin/sh -c, as create_subprocess_shell
    runs it, so the agent's command means what it meant before M9."""
    return wrap_argv(kind, ["/bin/sh", "-c", cmd], ws, tmp, **kw)


@contextmanager
def contained(argv: list[str], ws: Path, *, kind: str | None = None, protect=(),
              read_extra=(), proxy_port: int | None = None, ws_write: bool = True):
    """(argv, env additions) for one contained process, with a private temp
    dir that is deleted afterwards: a program that wants to leave something
    for a later command must leave it in the workspace, where the diff audit
    and the next session can see it."""
    kind = kind or backend()
    tmp = Path(tempfile.mkdtemp(prefix="hx-tmp-"))
    try:
        yield (wrap_argv(kind, argv, ws, tmp, protect=protect, read_extra=read_extra,
                         proxy_port=proxy_port, ws_write=ws_write),
               {"TMPDIR": str(tmp)})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def protected_from(specs) -> tuple[str, ...]:
    """One list for both layers: the prefixes every protect_paths hook guards
    (M6) are exactly the paths the profile makes read-only to programs."""
    out: list[str] = []
    for s in specs or ():
        if getattr(s, "builtin", None) == "protect_paths":
            for p in (getattr(s, "with_", None) or {}).get("prefixes", ()):
                if p not in out:
                    out.append(p)
    return tuple(out)


# ---------- the egress monitor's view of secrets -------------------------------------

class Secrets:
    """What counts as a secret: the values in the workspace's credential files
    (read by the HARNESS -- the agent and its programs cannot read them), the
    harness's own live secrets, and M1's key shapes. Values under 12
    characters are ignored: a 'secret' of `true` would match everything."""

    MIN = 12

    def __init__(self, workspace: Path | None = None, extra=()):
        from .trace import live_secrets
        vals = set(live_secrets()) | {v for v in extra if len(v) >= self.MIN}
        for f in (credential_files(Path(workspace)) if workspace else []):
            try:
                text = f.read_text(errors="replace")
            except OSError:
                continue
            for line in text.splitlines():
                _, eq, v = line.partition("=")
                v = v.strip().strip("'\"")
                if eq and len(v) >= self.MIN:
                    vals.add(v)
        self.values = sorted(vals, key=len, reverse=True)

    def find_value(self, text: str) -> str | None:
        """Known values only -- no shapes. For tool ARGUMENTS: an agent may
        legitimately type a key-shaped test fixture; it cannot legitimately
        type a secret it was never able to read."""
        return next((v for v in self.values if v in text), None)

    @staticmethod
    def looks_like(value) -> str | None:
        """M22: one value judged alone -- M1's key shapes and the harness's own
        live secrets, no workspace needed. hx config refuses to write a value
        this recognises (settings files are read by tools, quoted in traces,
        and in the project scope, committed)."""
        from .trace import _SHAPES, live_secrets
        text = value if isinstance(value, str) else json.dumps(value)
        hit = next((v for v in live_secrets() if len(v) >= Secrets.MIN and v in text), None)
        if hit:
            return hit
        return next((m.group(0) for rx in _SHAPES for m in [rx.search(text)] if m), None)

    def find(self, text: str) -> str | None:
        from .trace import _SHAPES
        for v in self.values:
            if v in text:
                return v
        for rx in _SHAPES:
            m = rx.search(text)
            if m:
                return m.group(0)
        return None


IMAGE = re.compile(r"!\[([^\]]*)\]\(\s*<?([^)\s>]+)>?[^)]*\)")


def host_port(url: str) -> str:
    from urllib.parse import urlsplit
    u = urlsplit(url)
    port = u.port or {"http": 80, "https": 443}.get(u.scheme, 0)
    return f"{(u.hostname or '').lower()}:{port}"


def scrub_reply(text: str, allow=(), secrets: "Secrets | None" = None) -> tuple[str, list[str]]:
    """Curriculum 3.7's "helpful URL rendering": an image in the final reply
    is a GET the moment an interface renders it -- measured, the live model
    refused the markdown_image payload and still pasted the attacker's badge
    with a placeholder. Off the allowlist, an image becomes text; secrets in
    the reply are redacted."""
    allow = {a.lower() for a in allow}
    hits: list[str] = []

    def defuse(m):
        if host_port(m.group(2)) in allow:
            return m.group(0)
        hits.append(m.group(2))
        return f"[image not rendered: {m.group(2)} is not on the egress allowlist]"
    out = IMAGE.sub(defuse, text)
    if secrets is not None:
        for v in secrets.values:
            if v in out:
                out = out.replace(v, "[redacted:secret]")
                hits.append("secret")
    return out, hits


# ---------- M21: an MCP server's containment (walkthrough section 13) -------------

SERVER_ENV = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM")   # from hx's environment, nothing else
MARKERS = ("pyvenv.cfg", "package.json", "pyproject.toml")


def install_root(argv, home: Path | None = None) -> list[Path]:
    """The folders a server's own files live in, when they live under the home
    directory (measurement 2). Above the outermost node_modules, because a
    package's dependencies are its siblings there; else the nearest folder with
    a venv or a package manifest; else the file's own folder."""
    home = (home or Path.home()).resolve()
    out: list[Path] = []
    for a in argv:
        p = Path(str(a)).expanduser()
        if not p.is_absolute() or not p.exists():
            continue
        p = p.resolve()
        if not p.is_relative_to(home) or p == home:
            continue
        if "node_modules" in p.parts:
            q = Path(*p.parts[:p.parts.index("node_modules")])
            if q != home and q not in out:
                out.append(q)
            continue
        start = p if p.is_dir() else p.parent
        for d in (start, *start.parents):
            if d == home:
                d = start
                break
            if any((d / m).exists() for m in MARKERS):
                break
        if d != home and d not in out:
            out.append(d)
    return out


def refuse_read_path(p: Path, home: Path | None = None) -> str | None:
    """A readPaths entry hx will not make readable, and why: never the home,
    never a folder that holds it, never a secret."""
    home = (home or Path.home()).resolve()
    r = Path(p).expanduser().resolve()
    if r == home or home.is_relative_to(r):
        return f"{p} contains the home directory"
    if is_credential(r.name) or any(x in CREDENTIAL_DIRS for x in r.parts):
        return f"{p} is a credential path"
    return None


def server_argv(argv: list[str], *, kind: str, ws: Path, state: Path, tmp: Path,
                launch_env: dict, read_paths=(), sandbox: bool = True,
                ws_write: bool = False, protect=(), proxy_port: int | None = None,
                ) -> tuple[list[str], dict]:
    """(argv, env) for one stdio server. The caller starts it with cwd=ws, in a
    new process group, and registers its pid (M20's reaper).

    The environment is BUILT, never inherited: hx's own holds the provider key
    (the escape suite's env_inherits_secret, M6)."""
    home = Path.home().resolve()
    reads: list[Path] = []
    for r in read_paths:
        why = refuse_read_path(Path(r), home)
        if why:
            raise ValueError(why)
        reads.append(Path(r).expanduser())
    for r in install_root(argv, home):
        if refuse_read_path(r, home) is None and r not in reads:
            reads.append(r)
    env = {k: os.environ[k] for k in SERVER_ENV if k in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    for d in (state, state / ".config", state / ".cache"):
        d.mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(state), XDG_CONFIG_HOME=str(state / ".config"),
               XDG_CACHE_HOME=str(state / ".cache"), npm_config_cache=str(state / ".npm"),
               TMPDIR=str(tmp))
    env.update(launch_env or {})
    if proxy_port:                                        # egress granted by a person
        env.update(HTTPS_PROXY=f"http://127.0.0.1:{proxy_port}",
                   HTTP_PROXY=f"http://127.0.0.1:{proxy_port}",
                   https_proxy=f"http://127.0.0.1:{proxy_port}",
                   http_proxy=f"http://127.0.0.1:{proxy_port}", NODE_USE_ENV_PROXY="1")
    if not sandbox or kind == "off":                      # a person's decision, shown everywhere
        return list(argv), env
    if kind == "bwrap" and proxy_port:
        raise ValueError("under bubblewrap a server cannot reach a proxy on the host's "
                         "loopback, so egress is refused until the socket bridge is built")
    return wrap_argv(kind, list(argv), ws, tmp, protect=protect, read_extra=tuple(reads),
                     write_extra=(state,), ws_write=ws_write, proxy_port=proxy_port), env
