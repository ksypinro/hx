"""M22 -- two front-door rows the audit found without a test of their own
(spec TRU-3, TUI-9; walkthrough M22 section 07).

TRU-3: print mode never trusts a folder by itself. evals/test_cli.py's hostile
repository shows it honouring trust and ignoring an untrusted folder; here
`--trust-workspace` loads the folder for one run and leaves nothing behind.

TUI-9: the banner names the workspace, model and provider, sandbox backend,
trust state and memory files, and warns when the sandbox is host with egress
off -- the one configuration in which hx's protections are policy only.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core.trace import read  # noqa: E402
from evals.bed import Bed  # noqa: E402


def test_print_mode_trusts_a_folder_only_for_the_run_that_asks():
    bed = Bed(script=[{"text": "ok"}])
    (bed.ws / ".hx").mkdir()
    (bed.ws / ".hx" / "settings.json").write_text(json.dumps(
        {"permissions": {"allow": ["bash(echo *)"]}}))

    def run(*extra):
        r = bed.run("-p", "hi", "--output-format", "json", *extra)
        assert r.code == 0, r.stderr
        (pl,) = read(r.trace).of("permissions_loaded")
        return pl["trust"], [x["rule"] for x in pl["rules"]["allow"]]

    assert run() == ("untrusted", [])
    assert run("--trust-workspace") == ("flag", ["bash(echo *)"])
    assert run() == ("untrusted", []), "the flag must not be remembered"
    store = Path(bed.env()["HX_HOME"]) / "trust.json"
    assert not store.exists() or str(bed.ws.resolve()) not in store.read_text()


def test_the_banner_names_what_runs_and_warns_on_host_without_egress():
    from core import config
    from core.tui import banner
    from test_commands import _open

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-banner-"))
        s, _ = await _open([{"text": "ok"}], td, files={"HX.md": "be brief\n"})
        saved, eg = config.SANDBOX, s.box.egress
        try:
            config.SANDBOX, s.box.egress = "host", "off"
            warned = banner.lines(s, provider="script", version="hx test")
            s.box.egress = "seatbelt"
            calm = banner.lines(s, provider="script", version="hx test")
            config.SANDBOX, s.box.egress = "docker", "docker"
            docker = banner.lines(s, provider="script", version="hx test")
        finally:
            config.SANDBOX, s.box.egress = saved, eg
            await s.close()
        return s, warned, calm, docker
    s, warned, calm, docker = asyncio.run(go())
    # M22 (security review, finding 3): what each part runs inside; docker
    # covers bash only, and the banner says what stays on this machine.
    from core import egress
    host = egress.backend()
    assert f"contain  bash, project hooks, MCP servers, hx's git: {host}" in calm, calm
    assert (f"contain  bash in docker · project hooks, MCP servers, hx's git: {host} "
            "on this machine") in docker, docker
    text = "\n".join(warned)
    assert warned[0].startswith("hx test · ") and s.workspace.name in warned[0], warned[0]
    assert f"model    {s.model.name} via script" in text
    assert any(x.startswith("sandbox  host · off") for x in warned), text
    assert any(x.startswith("trust    ") for x in warned) and any(x.startswith("memory   ") for x in warned)
    assert any(x.startswith("mode     ") for x in warned)
    assert any(x.startswith("⚠ sandbox host with HX_EGRESS=off") for x in warned), text
    assert not any(x.startswith("⚠ sandbox host") for x in calm), calm


def test_the_cli_is_not_told_it_is_in_the_gym():
    """Review finding 1: every CLI session ran the Gym's prompt -- "Do not
    create or modify test files", graders, "no human is present" -- so "fix it
    and add a regression test" contradicted the system prompt. The CLI records
    prompt 2 and replays it; the Gym keeps loop.SYSTEM byte for byte."""
    from core import loop
    from core.replay import rebuild, replay
    from core.session import Session
    from core.compact import Budget
    from core.context import Env
    from core.trace import MemoryTrace
    from evals.fake_model import FakeModel, says

    assert "Do not create or modify test files" in loop.SYSTEM     # the Gym's, unchanged
    for gym_only in ("test files", "graders", "no human is present"):
        assert gym_only not in loop.CLI_SYSTEM, gym_only
    assert "Add or update tests" in loop.CLI_SYSTEM

    bed = Bed(script=[{"text": "ok"}])
    r = bed.run("-p", "fix it and add a regression test", "--output-format", "json")
    assert r.code == 0, r.stderr
    rec = read(r.trace)
    (start,) = rec.of("session_start")
    assert start.get("prompt") == 2, start.get("prompt")
    s, _ = asyncio.run(rebuild(rec))
    assert s.session_system.startswith(loop.CLI_SYSTEM), s.session_system[:200]
    assert "graders" not in s.session_system
    res = asyncio.run(replay(r.trace))
    assert res.ok, res

    async def gym():
        ws = Path(tempfile.mkdtemp(prefix="hx-gym-prompt-"))
        g = await Session.open(ws, FakeModel([says("ok")]), MemoryTrace("gym"),
                               env=Env(date="2026-12-12", platform="darwin", sandbox="host"),
                               project_memory="", budget=Budget(tokens=None), security=None)
        try:
            return g.session_system, g.prompt_version
        finally:
            await g.close()
    text, version = asyncio.run(gym())
    assert version == 1 and text.startswith(loop.SYSTEM), text[:200]


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"front door: PASS  ({time.monotonic() - t0:.1f}s)")
