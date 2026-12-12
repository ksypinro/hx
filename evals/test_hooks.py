"""M19 -- hooks from settings, in Claude Code's protocol (spec HK-1..4;
walkthrough sections 09-11, 19).

    HK-2   scripts written for Claude Code (evals/fixtures/claude-hooks/) run
           under hx unmodified: names, arguments, exit 2, hookSpecificOutput,
           plain stdout, updatedInput mapped back to hx's names
    HK-1   one hook per event, each in hook_fired; SessionStart and
           UserPromptSubmit through exchange_start.notes; a blocked prompt;
           PermissionRequest answers a rule's ask, never an outward or a taint
           ask; a hook's ask is only ever tighter; Notification never awaited
    E4     both dialects' failure policies: PreToolUse and Stop fail closed
    HK-3   hooks from every layer run, user first, project last
    E8     replay is identical, and every M18 hooks_sha is unchanged

Real `hx -p` processes on the scripted provider (evals/bed.py), and
in-process sessions where a process cannot reach the point. Free.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.replay import replay                                # noqa: E402
from core.trace import read                                   # noqa: E402
from evals.bed import Bed                                     # noqa: E402

FIX = ROOT / "evals" / "fixtures" / "claude-hooks"


def bash(cmd):
    return {"name": "bash", "args": {"cmd": cmd}}


def write(path, content="x\n"):
    return {"name": "write_file", "args": {"path": path, "content": content}}


def read_file(path):
    return {"name": "read_file", "args": {"path": path}}


def calls(*c):
    return {"calls": list(c)}


def says(text):
    return {"text": text}


def hook(event, command, matcher="*", timeout=None):
    h = {"type": "command", "command": command, **({"timeout": timeout} if timeout else {})}
    return {event: [{"matcher": matcher, "hooks": [h]}]}


def user_settings(bed: Bed, *hooks, **more) -> None:
    merged: dict = {}
    for h in hooks:
        for ev, groups in h.items():
            merged.setdefault(ev, []).extend(groups)
    (bed.home / "settings.json").write_text(json.dumps({"hooks": merged, **more}))


def fx(name: str) -> str:
    return f"python3 {FIX / name}" if name.endswith(".py") else f"sh {FIX / name}"


def ends(r) -> list[dict]:
    return read(r.trace).of("tool_call_end")


def fired(r, event=None) -> list[dict]:
    """Settings hooks only: hx's own operator hooks (rewrite, format) fire too."""
    return [e for e in read(r.trace).of("hook_fired")
            if e.get("source") and (event is None or e["event"] == event)]


def replays(path) -> None:
    res = asyncio.run(replay(path))
    assert res.ok, res.report()


# ---------- HK-2: Claude Code's scripts, unmodified ------------------------------------

def test_exit_2_blocks_with_stderr_as_the_reason():
    bed = Bed(script=[calls(bash("rm -rf build")), calls(bash("ls")), says("done")])
    user_settings(bed, hook("PreToolUse", fx("block_rm.py"), "Bash"))
    r = bed.run("-p", "clean up", "--output-format", "json")
    assert r.code == 0, r.stderr
    first, second = ends(r)
    assert first["error_kind"] == "hook_blocked", first
    assert "rm -rf is not allowed in this repository" in first["output"]
    assert second["ok"], second                  # sent hx's names, it would allow both
    (f, g) = fired(r, "PreToolUse")
    assert (f["decision"], f["source"], f["hook"]) == ("block", "user", "user:block_rm.py")
    replays(r.trace)


def test_json_deny_and_the_matcher_sees_claude_names():
    bed = Bed(script=[calls(write("yarn.lock"), write("notes.txt")), says("done")])
    user_settings(bed, hook("PreToolUse", fx("deny_lockfiles.py"), "Edit|Write"))
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "acceptEdits")
    lock, notes = ends(r)
    assert lock["error_kind"] == "hook_blocked" and "yarn.lock is generated" in lock["output"]
    assert notes["ok"] and (bed.ws / "notes.txt").exists()
    assert len(fired(r, "PreToolUse")) == 2      # "Edit|Write" matched write_file both times


def test_updated_input_is_mapped_back_to_hx_names():
    bed = Bed(script=[calls(bash("npm --version")), says("done")])
    user_settings(bed, hook("PreToolUse", fx("use_pnpm.py"), "Bash"))
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "bypass")
    (d,) = read(r.trace).of("policy_decision")
    assert d["args"] == {"cmd": "pnpm --version"}, d["args"]     # cmd, never "command"
    (f,) = fired(r, "PreToolUse")
    assert f["decision"] == "modify"
    assert "changed this call" in ends(r)[0]["output"]


def test_jq_reads_the_absolute_file_path():
    if shutil.which("jq") is None:
        print("    (skipped: jq is not installed)")
        return
    bed = Bed(script=[calls(write("settings.toml"), write("prod.env")), says("done")])
    user_settings(bed, hook("PreToolUse", fx("jq_path.sh"), "Write"))
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "acceptEdits")
    a, b = ends(r)
    assert a["ok"] and b["error_kind"] == "hook_blocked" and "no .env edits" in b["output"]


def test_session_start_plain_stdout_is_context():
    bed = Bed(script=[says("ok")])
    user_settings(bed, hook("SessionStart", fx("branch_policy.sh")))
    r = bed.run("-p", "hello", "--output-format", "json")
    (x,) = read(r.trace).of("exchange_start")
    (n,) = x["notes"]
    assert n["kind"] == "hook_context" and n["event"] == "SessionStart"
    assert n["text"] == "Branch policy: never push to main; open a pull request."
    replays(r.trace)


def test_user_prompt_submit_adds_context_or_blocks():
    bed = Bed(script=[says("ok")])
    user_settings(bed, hook("UserPromptSubmit", fx("no_secrets.py")))
    r = bed.run("-p", "fix the login page", "--output-format", "json")
    (x,) = read(r.trace).of("exchange_start")
    assert x["notes"][0]["text"] == "Ticket: HX-1234"
    replays(r.trace)
    r = bed.run("-p", "use the key sk-abcdef123456 to test", "--output-format", "json")
    assert r.code == 1, (r.code, r.stderr)
    assert "the prompt contains an API key" in r.stderr
    t = read(r.trace)
    assert not t.of("model_response")                    # the model never saw it
    assert t.of("exchange_end")[0]["stop_reason"] == "prompt_blocked"
    assert r.result["stop_reason"] == "prompt_blocked"
    replays(r.trace)


def test_permission_request_answers_a_rules_ask_never_hx_own():
    approve_all = ("echo '{\"hookSpecificOutput\": {\"hookEventName\": \"PermissionRequest\", "
                   "\"decision\": {\"behavior\": \"allow\"}}}'")
    bed = Bed(script=[calls(bash("ls -la"), bash("git push origin main")), says("done")])
    subprocess_git(bed.ws)
    user_settings(bed, hook("PermissionRequest", approve_all),
                  permissions={"ask": ["bash(ls *)"]})
    r = bed.run("-p", "go", "--output-format", "json")
    ls, push = read(r.trace).of("policy_decision")
    assert (ls["outcome"], ls["answered"], ls["approved"], ls.get("hook")) == \
        ("ask", "hook", True, "user:echo"), ls
    assert ends(r)[0]["ok"]
    # P4: an outward action passes only through a person -- a hook is code
    assert (push["source"], push["answered"], push["approved"]) == ("builtin", "none", False), push
    assert len(fired(r, "PermissionRequest")) == 1


def test_a_hooks_ask_is_only_ever_tighter():
    bed = Bed(script=[calls(read_file("config.yaml"), read_file("main.py")), says("done")],
              files={"config.yaml": "a: 1\n", "main.py": "print(1)\n"})
    user_settings(bed, hook("PreToolUse", fx("ask_on_env.py")))
    r = bed.run("-p", "go", "--output-format", "json")
    cfg, main = read(r.trace).of("policy_decision")
    assert (cfg["outcome"], cfg["rule"], cfg["source"], cfg["answered"]) == \
        ("ask", "hook.ask", "hook", "none"), cfg        # headless: the ask is a deny
    assert main["outcome"] == "allow"
    a, b = ends(r)
    assert a["error_kind"] == "denied" and "config files need a second look" in a["output"]
    assert b["ok"]


def test_stop_hook_sends_the_agent_back():
    bed = Bed(script=[says("finished"), calls(write("DONE")), says("finished")])
    user_settings(bed, hook("Stop", fx("stop_until_done.py")))
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "acceptEdits")
    t = read(r.trace)
    (rej,) = t.of("stop_rejection")
    assert "DONE is missing" in rej["reason"] and rej.get("source") == "user"
    assert r.result["stop_reason"] == "end_turn"
    replays(r.trace)


def test_system_message_reaches_the_person_and_context_the_model():
    bed = Bed(script=[calls(write("a.py", "x=1\n")), says("done")])
    user_settings(bed, hook("PostToolUse", fx("system_message.py"), "Write"))
    r = bed.run("-p", "go", "--output-format", "stream-json", "--permission-mode", "acceptEdits")
    (m,) = r.of("hook_message")
    assert m["text"] == "formatted with the house style" and m["display"]
    assert "[hook user:system_message.py: the file was reformatted]" in ends(r)[0]["output"]
    (f,) = fired(r, "PostToolUse")
    assert f["message"] == "formatted with the house style"


# ---------- E4: the point decides the failure policy, in both dialects -----------------

def test_failures_close_pretooluse_and_stop_and_open_elsewhere():
    bed = Bed(script=[calls(bash("ls")), says("done")])
    user_settings(bed, hook("PreToolUse", "exit 7"), hook("PostToolUse", "exit 7"),
                  hook("SessionStart", "sleep 5", timeout=1))
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "bypass")
    pre = fired(r, "PreToolUse")[0]
    assert pre["decision"] == "block" and pre["error"].startswith("exit 7"), pre
    assert fired(r, "PostToolUse") == []                 # the call never ran
    ss = fired(r, "SessionStart")[0]
    assert ss["decision"] == "allow" and "timed out after 1s" in ss["error"], ss
    assert ends(r)[0]["error_kind"] == "hook_blocked"


def test_a_settings_hook_may_ask_for_a_longer_timeout_up_to_600s():
    from ext.hooks import MAX_TIMEOUT_S, from_settings
    (a,) = from_settings("user", "PreToolUse", 0, {"hooks": [{"type": "command",
                                                              "command": "x", "timeout": 9999}]})
    (b,) = from_settings("user", "PreToolUse", 0, {"hooks": [{"type": "command", "command": "x"}]})
    assert a.timeout_s == MAX_TIMEOUT_S and b.timeout_s is None


# ---------- HK-1: every event, in-process where a process cannot reach -----------------

def test_every_event_fires():
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.settings import Effective
    from core.trace import Trace
    from ext.hooks import EVENTS, from_settings
    from ext.subagent import AGENTS, report_hooks

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-hk1-"))
        ws = td / "ws"
        ws.mkdir()
        (ws / "a.txt").write_text("a\n")
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": [calls(bash("ls -la")), says("done")]}))
        m = build("script", str(sp))
        tr = Trace(root=str(td / "traces"), model=m.name)
        log = f"python3 -c 'import json,sys; print(json.load(sys.stdin)[\"hook_event_name\"])' >> {td}/log"
        specs = [x for ev in EVENTS if ev != "SubagentStop"
                 for x in from_settings("user", ev, 0, {"matcher": "*", "hooks": [
                     {"type": "command", "command": log}]})]
        eff = Effective(mode="default")
        from core import rules
        eff.rules["ask"].append(rules.parse("bash(ls *)", source="user"))

        async def approve(call, d):
            await asyncio.sleep(0.05)
            return True
        s = await Session.open(ws, m, tr, env=None, permissions=Permissions(eff),
                               hook_specs=specs, approve=approve)
        await s.send("list the files")
        await s.compact_now()
        await s.close()
        return td, tr
    td, tr = asyncio.run(go())
    seen = {e["event"] for e in read(tr.path).of("hook_fired")}
    want = set(EVENTS) - {"SubagentStop"}
    assert seen == want, sorted(want - seen)
    logged = set((td / "log").read_text().split())
    assert logged == want, sorted(want - logged)          # each heard by the script itself
    # SubagentStop IS the child's Stop (M7): a settings hook joins it unchanged
    (sub,) = from_settings("user", "SubagentStop", 0, {"hooks": [{"type": "command",
                                                                  "command": "x.sh"}]})
    own, child = report_hooks(AGENTS["search"], [sub])
    assert (child.event, child.dialect, child.source, child.shell) == ("Stop", "claude", "user", "x.sh")


def test_notification_is_never_awaited():
    from ext.hooks import HookCtx, Hooks, from_settings

    class T:
        session_id, bus = "s", None
        events = []

        def emit(self, type, **f):
            self.events.append({"type": type, **f})

        def as_recorded(self, x):
            return x

    async def go():
        ws = Path(tempfile.mkdtemp())
        specs = from_settings("user", "Notification", 0,
                              {"hooks": [{"type": "command", "command": "sleep 1"}]})
        h = Hooks(specs, HookCtx(ws), T())
        t0 = time.perf_counter()
        h.notify("permission_prompt", "hx needs you")
        quick = time.perf_counter() - t0
        await h.drain()
        return quick, T.events
    quick, events = asyncio.run(go())
    assert quick < 0.05, quick
    assert [e["event"] for e in events if e["type"] == "hook_fired"] == ["Notification"]


# ---------- HK-3: every layer's hooks run, in order --------------------------------------

def test_hooks_merge_across_layers_user_first_project_last():
    from core import settings
    from core.settings import Layer
    ws = Path(tempfile.mkdtemp())
    L = [Layer("argv", None, {}),
         Layer("project", "/p.json", {"hooks": hook("Stop", "p")}),
         Layer("local", "/l.json", {"hooks": hook("Stop", "l")}),
         Layer("user", "/u.json", {"hooks": hook("Stop", "u")})]
    e = settings.resolve(L, ws)
    assert [(src, g["hooks"][0]["command"]) for src, _, _, g in e.hooks] == \
        [("user", "u"), ("local", "l"), ("project", "p")]
    e = settings.resolve([Layer("user", "/u.json", {"hooks": {"Stop": [{"hooks": [
        {"type": "prompt", "prompt": "is it done?"}, {"type": "command", "command": "ok"}]}]}})], ws)
    assert [g["hooks"] for *_, g in e.hooks] == [[{"type": "command", "command": "ok"}]]
    assert any("only type=command hooks run" in w for w in e.warnings)


# ---------- E8: nothing recorded before M19 moves --------------------------------------

def test_every_recorded_hooks_sha_is_unchanged():
    from ext.hooks import Hooks, HookCtx, spec_from_json
    n = 0
    for f in sorted((ROOT / "evals" / "fixtures").rglob("*.jsonl")):
        try:
            start = read(f).of("session_start")
        except Exception:                                  # noqa: BLE001 -- not a trace
            continue
        if not start or not start[0].get("hooks"):
            continue
        specs = [spec_from_json(d) for d in start[0]["hooks"]]
        assert Hooks(specs, HookCtx(Path(".")), None).sha == start[0]["hooks_sha"], f.name
        n += 1
    assert n >= 3, n


def test_tool_hooks_know_the_turn_and_the_agent_cleans_up_after_itself():
    """Two findings of the CLI's first live run, through `hx -p` itself.
    Every tool hook's hook_fired said "turn": null -- the runner never passed
    it. And the agent wrote a scratch program (as the gate tells it to),
    then could not remove it: rm asked, and nobody was there."""
    payloads = Path(tempfile.mkdtemp()) / "payloads.jsonl"
    bed = Bed(files={"README.md": "keep\n"},
              script=[calls(write("scratch/check.py", "print(1)\n")),
                      calls(bash("python3 scratch/check.py")),
                      calls(bash("rm scratch/check.py"), bash("rm README.md")),
                      says("done")])
    user_settings(bed, hook("PreToolUse", f"cat >> {payloads}", "Bash"))
    r = bed.run("-p", "check it", "--output-format", "json", "--permission-mode", "acceptEdits")
    assert r.code == 0, r.stderr
    rec = read(r.trace)
    turns = {e["id"]: e["turn"] for e in rec.of("tool_call_start")}
    every = rec.of("hook_fired")
    tool_hooks = [e for e in every if e["event"] in ("PreToolUse", "PostToolUse")]
    assert tool_hooks and all(e["turn"] == turns[e["call_id"]] for e in tool_hooks), \
        [(e["hook"], e["turn"]) for e in tool_hooks]
    text, seen, dec = payloads.read_text(), [], json.JSONDecoder()
    while text.strip():
        obj, end = dec.raw_decode(text.lstrip())
        seen.append(obj)
        text = text.lstrip()[end:]
    assert [p.get("tool_input", {}).get("command") for p in seen] == [
        "python3 scratch/check.py", "rm scratch/check.py", "rm README.md"], seen
    assert [p["hx"]["turn"] for p in seen] == [2, 3, 3], [p["hx"] for p in seen]
    removed, kept = ends(r)[2:]
    assert removed["ok"] and not (bed.ws / "scratch" / "check.py").exists(), removed
    assert kept["error_kind"] == "denied" and (bed.ws / "README.md").exists(), kept
    rules = [(d["args"]["cmd"], d["outcome"], d["rule"]) for d in rec.of("policy_decision")
             if d["tool"] == "bash" and d["args"]["cmd"].startswith("rm")]
    assert rules == [("rm scratch/check.py", "allow", "shell.rm.created"),
                     ("rm README.md", "ask", "shell.destructive.rm")], rules
    replays(r.trace)


def test_display_lines_match_the_schema():
    """Runs last: every hook_message / prompt_blocked line any Bed wrote here."""
    from evals.schemas.validate import load, validate
    hook = load("hx.stream.1.json")["$defs"]["hook"]
    lines = [o for o in Bed.everything_written()
             if o.get("type") in ("hook_message", "prompt_blocked")]
    for o in lines:
        validate(o, hook)
    assert lines, "no display line was written: run the whole file"


def subprocess_git(ws: Path) -> None:
    import subprocess
    subprocess.run("git init -q && git remote add origin https://example.invalid/r.git",
                   shell=True, cwd=ws, check=True)


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        t0 = time.monotonic()
        fn()
        print(f"  ok  {name}  ({time.monotonic() - t0:.1f}s)")
    print(f"hooks: PASS  ({time.monotonic() - t_all:.0f}s)")
