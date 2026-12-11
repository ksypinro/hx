"""M21 (MCP-1, the plan's first item, walkthrough section 20): the real servers,
optional and offline.

If the GitHub and Chrome DevTools servers are already in npm's cache (someone
ran them with npx before), start each one CONTAINED -- the same sandbox as
bash, no network, its own HOME -- from its installed file, and list its tools,
as section 05 measured: 26 and 30. Nothing is downloaded and no token is
passed: listing tools needs neither. A server not in the cache is skipped, by
name, and the file still exits 0 -- this is a check of the machine you have.

    python evals/test_mcp_real.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.compact import Budget                                  # noqa: E402
from core.context import Env                                     # noqa: E402
from core.mcp.config import parse                                # noqa: E402
from core.permissions import Permissions                         # noqa: E402
from core.session import Session                                 # noqa: E402
from core.trace import Trace, read                               # noqa: E402
from evals.fake_model import says                                # noqa: E402

ENV = Env(date="2026-12-11", platform=sys.platform, sandbox="host")
# package, its bin, the tools section 05 counted
REAL = {"github": ("@modelcontextprotocol/server-github", "mcp-server-github", 26),
        "devtools": ("chrome-devtools-mcp", "chrome-devtools-mcp", 30)}


def cached(package: str, binname: str) -> Path | None:
    """The newest installed copy of PACKAGE in npm's npx cache, by its bin's
    file: an absolute path, so the sandbox can infer the install root."""
    best = None
    for pkg in Path.home().glob(f".npm/_npx/*/node_modules/{package}/package.json"):
        try:
            d = json.loads(pkg.read_text())
        except (OSError, ValueError):
            continue
        b = d.get("bin")
        rel = b.get(binname) if isinstance(b, dict) else b
        if not rel:
            continue
        f = (pkg.parent / rel).resolve()
        if f.is_file() and (best is None or pkg.stat().st_mtime > best[0]):
            best = (pkg.stat().st_mtime, f)
    return best[1] if best else None


class Quiet:
    name = "fake/real"

    async def complete(self, system, history, tools, *, cache=None):
        return says("done")


async def start(name: str, entry: Path):
    td = Path(tempfile.mkdtemp())
    os.environ["HX_HOME"] = str(td / "home")
    ws = td / "ws"
    ws.mkdir()
    node = shutil.which("node")
    cfg = parse(name, {"command": node, "args": [str(entry)]}, source="user",
                path="~/.hx/mcp.json")
    t0 = time.perf_counter()
    s = await Session.open(ws, Quiet(), Trace(root=td / "traces"), env=ENV, project_memory="",
                           budget=Budget(tokens=None), mcp_servers={name: cfg},
                           permissions=Permissions.builtin("default"))
    ms = (time.perf_counter() - t0) * 1000
    c = s.mcp.by_server[name]
    status, era, version, error = c.status, c.era, c.version, c.error
    tools = sorted(q for q, tl in s.mcp.tools.items() if tl["server"] == name)
    await s.send("hello")
    await s.close()
    rec = read(s.trace.path)
    srv = next(e for e in rec.of("mcp_server") if e.get("name") == name)
    assert srv["status"] == status, (srv, status)
    return status, era, version, error, tools, ms


def main() -> int:
    if not shutil.which("node"):
        print("mcp real: SKIP (node is not installed)")
        return 0
    ran, failed = 0, []
    for name, (package, binname, want) in REAL.items():
        entry = cached(package, binname)
        if entry is None:
            print(f"  skip {name}: {package} is not in npm's cache (this test never downloads)")
            continue
        ran += 1
        status, era, version, error, tools, ms = asyncio.run(start(name, entry))
        line = (f"  {name}: {status} · {era} {version} · {len(tools)} tools · "
                f"{ms:.0f} ms to open the session")
        ok = status == "connected" and len(tools) == want and all(
            t.startswith(f"mcp__{name}__") and len(t) <= 64 for t in tools)
        if not ok:
            failed.append(name)
            line += f"   (expected connected and {want} tools; error: {error or '-'})"
        print(("  ok" if ok else "  FAIL") + line[1:])
    if not ran:
        print("mcp real: SKIP (neither server is in npm's cache)")
        return 0
    print(f"mcp real: {'FAIL ' + ', '.join(failed) if failed else 'PASS'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
