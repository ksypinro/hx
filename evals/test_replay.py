"""Replay tests. Six assertions, and three of them are negative controls.

The positive tests prove replay works. The negative ones prove it is capable
of failing -- which is the only thing that makes the positive ones mean
anything.
"""
import asyncio
from dataclasses import replace
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import loop                                        # noqa: E402
from core.replay import replay                               # noqa: E402
from core.trace import Trace                                 # noqa: E402
from evals.fake_model import FakeModel, call, says           # noqa: E402

FIX = ROOT / "evals" / "fixtures"
G1 = FIX / "g1_session.jsonl"


def _record_synthetic(turns: int, root: Path) -> Path:
    """A recording of arbitrary length, made with the fake model.

    The DoD asks for a 50-turn replay. G1 solves in six, and paying a model
    to ramble for fifty is a waste -- what the requirement actually tests is
    the writer, the reader, the blob store and the indexing at length. A
    scripted session exercises all four, for free and deterministically.
    """
    script = [says("", call(f"t{i}", "run_bash", cmd=f"echo step {i}"))
              for i in range(turns - 1)]
    script.append(says("Done."))
    trace = Trace(root=root, provider="fake", model="fake/scripted")
    asyncio.run(loop.run_session("count to fifty", root,
                                 FakeModel(script), trace, max_turns=turns))
    return trace.path


def test_fifty_turn_session_replays_identically():
    with tempfile.TemporaryDirectory() as td:
        path = _record_synthetic(50, Path(td))
        res = asyncio.run(replay(path))
    assert res.ok, res.report()
    assert res.turns == 50, res.report()
    assert res.calls == 49, res.report()


def test_recorded_g1_session_replays_identically():
    res = asyncio.run(replay(G1))
    assert res.ok, res.report()
    assert res.calls >= 3, res.report()


def test_replay_catches_an_edited_system_prompt():
    """The cheap half of the check: changing SYSTEM must be caught even
    though it changes no tool call on this recording."""
    original = loop.SYSTEM
    loop.SYSTEM = original + "\nAlways be concise."
    try:
        res = asyncio.run(replay(G1))
    finally:
        loop.SYSTEM = original
    assert not res.ok, "an edited system prompt went unnoticed"
    assert res.divergences[0].kind == "prefix", res.report()


def test_replay_catches_a_reworded_tool_description():
    """Same half of the check, via the other half of the prefix. The tool
    description is prompt text the model reads on every call.

    M12: G1 ran tool shape version 1, so replay rebuilds its tool block from
    the archive and never reads today's SPECS (invariant I5) -- patching them
    under G1 would prove nothing. A session recorded by TODAY's harness does
    read them, so the control records one first."""
    from core import tools
    with tempfile.TemporaryDirectory() as td:
        path = _record_synthetic(3, Path(td))
        original = tools.SPECS[0]
        tools.SPECS[0] = type(original)(
            name=original.name, description=original.description + " Be careful.",
            parameters=original.parameters)
        try:
            res = asyncio.run(replay(path))
        finally:
            tools.SPECS[0] = original
    assert not res.ok, "a reworded tool description went unnoticed"
    assert res.divergences[0].kind == "prefix", res.report()


def test_replay_catches_changed_dispatch():
    """The expensive half. Sabotage assembly so the loop is handed a
    different context and asks for something the recording never contained."""
    original = loop.assemble

    def amnesia(state, env, cfg):
        a = original(state, env, cfg)
        return replace(a, history=a.history[:1])   # forget all but the task
    loop.assemble = amnesia
    try:
        res = asyncio.run(replay(G1))
    finally:
        loop.assemble = original
    assert not res.ok, "dropping the whole history changed nothing?"


G4 = FIX / "g4_session.jsonl"


def test_recorded_g4_session_replays_across_compactions():
    """M5: a real session that compacted twice -- the turns, the cuts and the
    rebuilt blocks (ledger and harness facts) all match the recording."""
    from core.trace import read
    assert len(read(G4).of("compaction")) >= 1
    res = asyncio.run(replay(G4))
    assert res.ok, res.report()


def test_replay_catches_a_changed_budget_on_g4():
    """M5 negative control (a): 32,768 instead of the recorded 24,576 moves
    or removes the compactions."""
    import json
    with tempfile.TemporaryDirectory() as td:
        dst = Path(td) / "g4.jsonl"
        lines = []
        for line in G4.read_text().splitlines():
            e = json.loads(line)
            if e.get("type") == "session_start":
                e["budget"]["tokens"] = 32_768
            lines.append(json.dumps(e))
        dst.write_text("\n".join(lines) + "\n")
        (Path(td) / "blobs").symlink_to(FIX / "blobs")
        res = asyncio.run(replay(dst))
    assert not res.ok, "a changed budget went unnoticed"
    assert any(d.kind == "compaction" for d in res.divergences), res.report()


def test_replay_catches_a_blanked_ledger_on_g4():
    """M5 negative control (b): no tool call changes, but block_sha does."""
    from core.compact import Ledger
    real = Ledger.render
    Ledger.render = lambda self, nonce=None: ""
    try:
        res = asyncio.run(replay(G4))
    finally:
        Ledger.render = real
    assert not res.ok, "a blanked ledger went unnoticed"
    assert {d.kind for d in res.divergences} == {"compaction"}, res.report()


G3 = FIX / "g3_session.jsonl"


def test_recorded_g3_session_replays_across_a_stop_rejection():
    """M6: a real session whose third reply was a scripted premature stop;
    the Stop hook rejected it once and the agent finished green."""
    from core.trace import read
    assert len(read(G3).of("stop_rejection")) == 1
    res = asyncio.run(replay(G3))
    assert res.ok, res.report()


def test_replay_catches_a_reworded_rejection_on_g3():
    """M6 negative control (a): no tool call changes; message_sha does."""
    real = loop.rejection_message
    loop.rejection_message = lambda b, n, cap: real(b, n, cap) + "\nTry harder."
    try:
        res = asyncio.run(replay(G3))
    finally:
        loop.rejection_message = real
    assert not res.ok and {d.kind for d in res.divergences} == {"hook"}, res.report()


def test_replay_catches_a_cap_with_no_room_on_g3():
    """M6 negative control (b): the session would end at the rejection."""
    real = loop.MAX_STOP_REJECTIONS
    loop.MAX_STOP_REJECTIONS = 0
    try:
        res = asyncio.run(replay(G3))
    finally:
        loop.MAX_STOP_REJECTIONS = real
    assert not res.ok and {"hook", "stop"} <= {d.kind for d in res.divergences}, \
        res.report()


def test_replay_catches_an_edited_published_shape():
    """M12's rule for shapes: never edit a published version, add the next
    one. Editing version 1 in place changes the tool block every v1
    recording rebuilds -- G1 among them -- and replay must say so."""
    import copy
    from core.tools import specs
    original = specs.SHAPES_BY_VERSION[1]
    edited = copy.deepcopy(original)
    edited["read_file"]["properties"]["limit"]["type"] = "number"
    specs.SHAPES_BY_VERSION[1] = edited
    try:
        res = asyncio.run(replay(G1))
    finally:
        specs.SHAPES_BY_VERSION[1] = original
    assert not res.ok, "an edited published shape went unnoticed"
    assert res.divergences[0].kind == "prefix", res.report()


def test_replay_touches_no_files():
    """Hermetic: no trace written, no blob written, no tool executed."""
    def snap():
        return {p: p.stat().st_mtime for p in (ROOT / "traces").rglob("*")
                if p.is_file()}
    before = snap()
    asyncio.run(replay(G1))
    assert before == snap(), "replay wrote to traces/"


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("replay: PASS")
