"""M18 -- the task list and the approved plan (spec PLN-2, TOOL-4, TUI-8;
walkthrough section 12).

    validation    the whole list; statuses; one in progress; refused calls leave
                  the list unchanged
    PLN-2         after a forced compaction the list is in the block verbatim,
                  and so is the approved plan
    rewind        a conversation rewind puts back the list it had; the rewind
                  event carries it for the footer
    resume        replay rebuilds the list from the recorded calls (I2)
    interrupt     a todo call that never ran leaves the old list
    old blocks    an empty list renders nothing: every pre-M18 block is
                  byte-identical
    the footer    its task count, folded from the trace, equals the list

The scripted provider. Free.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                                      # noqa: E402


def c(tool, /, **args):
    return {"name": tool, "args": args}


def todo(*pairs):
    return c("todo", items=[{"content": t, "status": st} for t, st in pairs])


U = {"usage": {"input_tokens": 2000, "output_tokens": 50}}


async def _open(td: Path, turns, *, mode="bypass", budget=None, ask=None, files=None):
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    from ext import planning
    ws = td / "ws"
    ws.mkdir(exist_ok=True)
    for k, v in (files or {}).items():
        (ws / k).write_text(v)
    sp = td / "s.json"
    sp.write_text(json.dumps({"turns": turns}))
    m = build("script", str(sp))
    tr = Trace(root=str(td / "traces"), model=m.name)
    kw = {"budget": budget} if budget is not None else {}
    s = await Session.open(ws, m, tr, env=None, ask=ask,
                           extensions=(planning.extension(live=True),),
                           permissions=Permissions.builtin(mode), **kw)
    return s, tr, ws


def test_validation():
    from ext.planning import MAX_CHARS, MAX_ITEMS, check_items
    ok = [{"content": "a", "status": "pending"}, {"content": "b", "status": "in_progress"},
          {"content": "c", "status": "completed"}]
    assert check_items(ok) is None
    bad = {
        "empty": [],
        "not a list": {"content": "a", "status": "pending"},
        "no status": [{"content": "a"}],
        "bad status": [{"content": "a", "status": "doing"}],
        "no content": [{"content": " ", "status": "pending"}],
        "long": [{"content": "x" * (MAX_CHARS + 1), "status": "pending"}],
        "too many": [{"content": "a", "status": "pending"}] * (MAX_ITEMS + 1),
        "two in progress": [{"content": "a", "status": "in_progress"},
                            {"content": "b", "status": "in_progress"}],
    }
    for why, items in bad.items():
        assert check_items(items), why


def test_a_refused_update_leaves_the_list_and_says_why():
    td = Path(tempfile.mkdtemp(prefix="hx-todo-"))

    async def go():
        s, tr, _ = await _open(td, [
            {"calls": [todo(("a", "in_progress"), ("b", "pending"))]},
            {"calls": [todo(("a", "in_progress"), ("b", "in_progress"))]},
            {"text": "ok"}])
        await s.send("go")
        items = list(s.tasks.items)
        await s.close()
        return items, read(tr.path)
    items, rec = asyncio.run(go())
    assert items == [{"content": "a", "status": "in_progress"},
                     {"content": "b", "status": "pending"}], items
    ends = rec.of("tool_call_end")
    assert ends[0]["output"] == "Task list updated: 0 of 2 completed; working on: a."
    assert ends[1]["error_kind"] == "bad_args" and "unchanged" in ends[1]["output"]


def test_the_list_and_the_plan_survive_a_forced_compaction_verbatim():
    """PLN-2: 'the task list surviving a forced compaction verbatim'."""
    from core.compact import Budget
    from core.policy import Reply
    from core.replay import replay
    td = Path(tempfile.mkdtemp(prefix="hx-todo-"))
    plan = "1. Change total().\n2. Add tests.\n3. Run pytest."

    async def approve(kind, payload):
        return Reply(1, "", "person")

    async def go():
        s, tr, _ = await _open(td, [
            {"calls": [c("exit_plan", plan=plan)], **U},
            {"calls": [todo(("Change total()", "completed"), ("Add tests", "in_progress"),
                            ("Run pytest", "pending"))], **U},
            *[{"calls": [c("list_dir", path=".")], **U}] * 8,
            {"text": "done", **U}],
            mode="plan", ask=approve,
            budget=Budget(tokens=100_000, force_turns=(10,)))
        await s.send("go")
        await s.close()
        return tr
    tr = asyncio.run(go())
    rec = read(tr.path)
    assert rec.of("compaction"), "the forced compaction did not happen"
    block = next(x for x in _history_texts(tr) if x.startswith("<compacted-context"))
    want = ("<approved-plan>\n" + plan + "\n</approved-plan>\n<task-list>\n"
            "[x] Change total()\n[>] Add tests\n[ ] Run pytest\n</task-list>\n")
    assert want in block, block
    assert block.index("</harness-facts>") < block.index("<approved-plan>") < block.index("<summary>")
    res = asyncio.run(replay(tr.path))                      # block_sha rebuilt from the record
    assert res.ok, res.report()


def _history_texts(tr) -> list[str]:
    """The texts of the last request's steps: replay the trace and read them."""
    from core.replay import rebuild
    from core.trace import read as rd

    async def go():
        s, _ = await rebuild(rd(tr.path))
        return [getattr(x, "text", "") for x in s.history]
    return asyncio.run(go())


def test_an_empty_list_changes_no_old_block():
    from core.compact import Facts, Ledger, Tasks, render_block
    L, F = Ledger(), Facts()
    old = render_block(L, F, "the summary", 4, 1, "", "")
    assert render_block(L, F, "the summary", 4, 1, "", "", Tasks().render()) == old
    assert Tasks().render() == ""


def test_a_rewind_restores_the_list_it_had():
    from core.replay import replay
    from core.tui.footer import from_trace
    td = Path(tempfile.mkdtemp(prefix="hx-todo-"))

    async def go():
        s, tr, _ = await _open(td, [
            {"calls": [todo(("a", "in_progress"))]}, {"text": "one"},
            {"calls": [todo(("a", "completed"), ("b", "in_progress"))]}, {"text": "two"},
            {"text": "three"}])
        await s.send("one")
        await s.send("two")
        two = [dict(i) for i in s.tasks.items]
        await s.rewind(2, "conversation")                  # before "two": the list of "one"
        after2 = [dict(i) for i in s.tasks.items]
        await s.send("three")
        await s.rewind(1, "conversation")                  # before "one": no list at all
        after1 = [dict(i) for i in s.tasks.items]
        await s.close()
        return two, after2, after1, tr
    two, after2, after1, tr = asyncio.run(go())
    assert [i["content"] for i in two] == ["a", "b"]
    assert after2 == [{"content": "a", "status": "in_progress"}], after2
    assert after1 == []
    rec = read(tr.path)
    assert [e.get("tasks") for e in rec.of("rewind")] == [after2, []]
    assert from_trace(rec.events).todo is None              # the footer agrees
    assert asyncio.run(replay(tr.path)).ok


def test_a_resume_rebuilds_the_list_and_the_plan():
    from core.model import build
    from core.permissions import Permissions
    from core.policy import Reply
    from core.session import Session
    td = Path(tempfile.mkdtemp(prefix="hx-todo-"))

    async def approve(kind, payload):
        return Reply(1, "", "person")

    async def go():
        s, tr, ws = await _open(td, [
            {"calls": [c("exit_plan", plan="1. a\n2. b")]},
            {"calls": [todo(("a", "completed"), ("b", "in_progress"))]},
            {"text": "ok"}], mode="plan", ask=approve)
        await s.send("go")
        before = (list(s.tasks.items), s.tasks.plan)
        await s.close()
        r = await Session.resume(tr.path, build("script", str(td / "s.json")), workspace=ws,
                                 permissions=Permissions.builtin("acceptEdits"))
        after = (list(r.tasks.items), r.tasks.plan)
        told = r.mode_told
        await r.close()
        return before, after, told
    before, after, told = asyncio.run(go())
    assert before == after and after[1] == "1. a\n2. b", (before, after)
    assert told != "plan", told                     # the approval told it: no "off" note next


def test_an_update_that_never_ran_keeps_the_old_list():
    """An interrupt mid-batch: the todo call after the running one is answered
    'not run' (M11), so the list is what it was."""
    td = Path(tempfile.mkdtemp(prefix="hx-todo-"))

    async def go():
        s, tr, _ = await _open(td, [
            {"calls": [todo(("a", "in_progress"))]}, {"text": "one"},
            {"calls": [c("bash", cmd="sleep 5"), todo(("a", "completed"))]},
            {"text": "never"}])
        await s.send("one")
        task = asyncio.ensure_future(s.send("two"))
        for _ in range(200):
            await asyncio.sleep(0.02)
            if s._phase.at == "tools":
                break
        s.interrupt()
        r = await task
        items = [dict(i) for i in s.tasks.items]
        await s.close()
        return r, items, tr
    r, items, tr = asyncio.run(go())
    assert r.stop_reason == "interrupted"
    assert items == [{"content": "a", "status": "in_progress"}], items
    from core.tui.footer import from_trace
    assert from_trace(read(tr.path).events).todo == items


def test_the_footer_count_is_the_traces_last_list():
    from core.tui.footer import from_trace
    td = Path(tempfile.mkdtemp(prefix="hx-todo-"))

    async def go():
        s, tr, _ = await _open(td, [
            {"calls": [todo(("a", "in_progress"), ("b", "pending"))]},
            {"calls": [todo(("a", "completed"), ("b", "in_progress"))]},
            {"calls": [todo(("a", "completed"), ("b", "x"))]},          # refused
            {"text": "ok"}])
        await s.send("go")
        items = [dict(i) for i in s.tasks.items]
        await s.close()
        return items, tr
    items, tr = asyncio.run(go())
    f = from_trace(read(tr.path).events)
    assert f.todo == items and "tasks 1/2" in f.text(120), (f.todo, f.text(120))


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"todo: PASS  ({time.monotonic() - t_all:.1f}s)")
