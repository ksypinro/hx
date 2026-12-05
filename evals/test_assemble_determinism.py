"""M4: the assembler is pure, the prefix is stable, the history is append-only.

All keyless. The plan's gate is "first N tokens byte-identical across 10
turns"; the property the cache actually depends on is stronger -- every
request's content is a byte PREFIX of the next -- so that is what is tested.
"""
import asyncio
import datetime
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import loop, memory, tools                          # noqa: E402
from core.context import ContextConfig, Env, assemble         # noqa: E402
from core.context_lint import lint_prefix                     # noqa: E402
from core.protocol import AssistantStep, ToolStep, UserStep   # noqa: E402
from core.providers import AnthropicMessagesClient, OpenAIChatClient  # noqa: E402
from evals.fake_model import call, says                       # noqa: E402

ENV = Env(date="2026-11-24", platform="darwin", sandbox="host")
GOLDEN = ROOT / "evals" / "golden" / "turn1_openai_explicit.json"


def state_after(turns: int) -> dict:
    """A history that has completed `turns - 1` tool round-trips."""
    h = [UserStep("calc.py has a bug in running_total. Fix it.")]
    for t in range(1, turns):
        h.append(AssistantStep(says("", call(f"c{t}", "read_file", path=f"f{t}.py"))))
        h.append(ToolStep(f"c{t}", "read_file", f"     1| line {t}"))
    return {"history": h}


def render(state, explicit=True):
    a = assemble(state, ENV, ContextConfig(system=loop.SYSTEM))
    return OpenAIChatClient.render(a.system, list(a.history), a.plan, explicit)


def content_bytes(msgs) -> bytes:
    """The request as the cache sees it: content, with breakpoint markers
    stripped and parts flattened. The markers MOVE every turn (the rolling
    breakpoint), and moving them was measured not to cost a hit."""
    def norm(c):
        return "".join(p["text"] for p in c) if isinstance(c, list) else (c or "")
    return "".join(
        f"{m['role']}\x00{norm(m.get('content'))}\x00"
        f"{json.dumps(m.get('tool_calls'), sort_keys=True)}\x01"
        for m in msgs).encode()


def first_divergence(a: bytes, b: bytes) -> str:
    i = next((k for k in range(min(len(a), len(b))) if a[k] != b[k]), min(len(a), len(b)))
    return f"diverge at byte {i}: {a[i:i+60]!r} vs {b[i:i+60]!r}"


# ---------- the cache's actual invariant ---------------------------------

def test_each_request_is_a_byte_prefix_of_the_next():
    """M5's compaction will deliberately break this, and every token after
    its protected region becomes a guaranteed cache miss. That is the cost
    M5's trigger has to weigh."""
    renders = [content_bytes(render(state_after(t))) for t in range(1, 11)]
    for t in range(9):
        assert renders[t + 1].startswith(renders[t]), first_divergence(
            renders[t], renders[t + 1])


def test_raw_render_with_markers_is_not_append_only():
    """Documents the subtlety: the rolling marker moves, so the RAW JSON is
    not append-only. If this ever starts passing, the rolling breakpoint has
    stopped rolling -- and cache_hit will fall to the static ceiling."""
    raw = [json.dumps(render(state_after(t))).encode() for t in range(1, 4)]
    assert not raw[1].startswith(raw[0][:-1])


def test_first_n_bytes_identical_across_ten_turns():
    """The plan's literal gate, kept because it is what the plan names."""
    renders = [content_bytes(render(state_after(t))) for t in range(1, 11)]
    n = len(renders[0])
    assert all(r[:n] == renders[0] for r in renders)


# ---------- M5: across a compaction ----------------------------------------

def test_compaction_keeps_the_head_and_the_kept_turns_byte_identical():
    """Between compactions the prefix property above must hold exactly as
    strictly as before. AT a compaction it is replaced by three assertions:
    system, tool schemas and opening unchanged; a compaction event recorded
    for that turn (nothing compacts unannounced); and the kept turns
    byte-identical to the end of the history they were cut from."""
    from core.compact import SUMMARY_ASK, Budget
    from core.trace import MemoryTrace
    from evals.fake_model import SizedFake

    sent = []

    class Rec(SizedFake):
        async def complete(self, system, history, tools_, *, cache=None):
            sent.append((system, list(history), list(tools_)))
            return await super().complete(system, history, tools_, cache=cache)

    script = [says("", call(f"r{i}", "read_file", path="big.py", offset=i * 200))
              for i in range(20)] + [says("Done.")]

    async def run_tool(c, ws):
        return tools.ToolResult(output="\n".join(
            f"{i:>6}| v = {i}  # padding padding padding" for i in range(150)))

    tr = MemoryTrace()
    asyncio.run(loop.run_session("audit big.py", Path("/nonexistent"), Rec(script),
                                 tr, tool_runner=run_tool, max_turns=40, env=ENV,
                                 project_memory="", budget=Budget(tokens=12_000)))
    compacted = {e["turn"] for e in tr.events if e["type"] == "compaction"}
    assert len(compacted) >= 2, compacted

    is_ask = lambda h: isinstance(h[-1], UserStep) and h[-1].text.startswith(SUMMARY_ASK[:20])
    agent = [(s, h, t) for s, h, t in sent if not is_ask(h)]
    asks = [h for s, h, t in sent if is_ask(h)]
    assert len(asks) == len(compacted)
    asks = iter(asks)
    for turn in range(2, len(agent) + 1):
        (s0, h0, t0), (s1, h1, t1) = agent[turn - 2], agent[turn - 1]
        b0, b1 = (content_bytes(OpenAIChatClient.render(s, h, None, False))
                  for s, h in ((s0, h0), (s1, h1)))
        if turn not in compacted:
            assert b1.startswith(b0), f"turn {turn}: " + first_divergence(b0, b1)
            continue
        assert s1 == s0 and t1 == t0, f"turn {turn}: the prefix moved"
        assert h1[0] == h0[0], f"turn {turn}: the opening was rewritten"
        before = next(asks)[:-1]          # the full history the cut was made in
        kept = h1[2:]
        assert kept == before[len(before) - len(kept):], f"turn {turn}: kept turns changed"


# ---------- purity --------------------------------------------------------

def test_assembler_is_pure():
    cfg = ContextConfig(system=loop.SYSTEM)
    a = assemble(state_after(3), ENV, cfg)
    b = assemble(state_after(3), ENV, cfg)
    assert a == b


def test_env_none_leaves_the_opening_untouched():
    """How a pre-M4 trace replays faithfully: it had no environment block."""
    a = assemble(state_after(1), None, ContextConfig(system=loop.SYSTEM))
    assert a.history[0].text == state_after(1)["history"][0].text


def test_system_is_byte_identical_to_loop_system_when_memory_is_empty():
    """So the neutral prefix_sha did not move and the fixtures still replay."""
    a = assemble(state_after(1), ENV, ContextConfig(system=loop.SYSTEM))
    assert a.system == loop.SYSTEM


def test_golden_turn_one():
    """Any diff to the turn-1 request is a cache-invalidation event, so it
    must be intentional: HX_UPDATE_GOLDEN=1 rewrites the file, and the diff
    is reviewed in the commit."""
    got = json.dumps(render(state_after(1)), indent=1, sort_keys=True)
    if os.getenv("HX_UPDATE_GOLDEN") == "1" or not GOLDEN.exists():
        GOLDEN.write_text(got + "\n")
    assert got + "\n" == GOLDEN.read_text(), (
        "golden drift -- if intended, re-run with HX_UPDATE_GOLDEN=1 and "
        "say in the commit that the cached prefix changed")


# ---------- breakpoints ---------------------------------------------------

def test_markers_only_for_explicit_cache_models():
    implicit = json.dumps(render(state_after(4), explicit=False))
    assert "cache_control" not in implicit
    explicit = render(state_after(4), explicit=True)
    assert "cache_control" in json.dumps(explicit[0])          # system
    assert "cache_control" in json.dumps(explicit[-1])         # newest message
    assert explicit[-1]["role"] == "tool"                      # ...a tool result
    assert sum(json.dumps(m).count("cache_control") for m in explicit) == 2


# ---------- the lint ------------------------------------------------------

def test_lint_is_clean_on_the_real_prefix():
    assert lint_prefix(loop.SYSTEM, tools.SPECS) == []


def test_lint_catches_a_planted_timestamp():
    stamped = f"Build {datetime.datetime.now().isoformat()}\n" + loop.SYSTEM
    problems = lint_prefix(stamped, tools.SPECS)
    assert any("timestamp" in p for p in problems), problems


def test_lint_catches_a_layer_that_depends_on_env():
    """Simulates the real bug: a 'stable' layer built from env."""
    import core.context_lint as cl
    real = cl.assemble

    def leaky(state, env, cfg):
        return real(state, env, ContextConfig(system=cfg.system + env.date,
                                              memory=cfg.memory))
    cl.assemble = leaky
    try:
        problems = lint_prefix(loop.SYSTEM, tools.SPECS)
    finally:
        cl.assemble = real
    assert any("changed with env" in p for p in problems), problems


# ---------- memory --------------------------------------------------------

def test_memory_loader_imports_cycles_depth_and_size():
    d = Path(tempfile.mkdtemp())
    (d / "HX.md").write_text("root\n@a.md\n@b.md")
    (d / "a.md").write_text("A\n@shared.md")
    (d / "b.md").write_text("B\n@shared.md")
    (d / "shared.md").write_text("SHARED")
    assert memory.load([d / "HX.md"]).count("SHARED") == 1     # diamond, once

    (d / "x.md").write_text("@y.md")
    (d / "y.md").write_text("@x.md")
    try:
        memory.load([d / "x.md"])
        raise AssertionError("cycle not detected")
    except memory.MemoryCycle:
        pass

    for i in range(8):
        (d / f"c{i}.md").write_text(f"@c{i + 1}.md")
    (d / "c8.md").write_text("end")
    try:
        memory.load([d / "c0.md"])
        raise AssertionError("depth cap not enforced")
    except memory.MemoryTooDeep:
        pass

    (d / "big.md").write_text("x" * (memory.MAX_CHARS_PER_FILE + 1))
    try:
        memory.load([d / "big.md"])
        raise AssertionError("size cap not enforced")
    except memory.MemoryTooLarge:
        pass


def test_gym_workspaces_carry_no_memory():
    """The Gym must not pick up an operator's HX.md -- that would make a
    snapshot depend on the machine that produced it."""
    for task in (ROOT / "gym").iterdir():
        if (task / "workspace").exists():
            assert memory.load(memory.discover(task / "workspace")) == "", task


# ---------- native Anthropic usage normalisation (offline) ---------------

def test_native_anthropic_usage_is_normalised():
    """Native input_tokens counts only what came after the last cache hit.
    The adapter must sum it back to all input. Offline only: this client has
    still never run against the live API."""
    class U:
        input_tokens, output_tokens = 120, 30
        cache_read_input_tokens, cache_creation_input_tokens = 1800, 200

    class Resp:
        content, stop_reason, usage, model = [], "end_turn", U(), "claude-x"

        def model_dump(self):          # M14: the adapter feeds the dump to the fold
            return {"content": [], "stop_reason": "end_turn", "model": "claude-x",
                    "usage": {k: getattr(U, k) for k in (
                        "input_tokens", "output_tokens", "cache_read_input_tokens",
                        "cache_creation_input_tokens")}}

    class Msgs:
        async def create(self, **kw):
            self.kw = kw
            return Resp()

    c = object.__new__(AnthropicMessagesClient)
    c.name, c.max_tokens = "claude-x", 100
    c.client = type("C", (), {"messages": Msgs()})()
    a = assemble(state_after(2), ENV, ContextConfig(system=loop.SYSTEM))
    turn = asyncio.run(c.complete(a.system, list(a.history), tools.SPECS, cache=a.plan))
    assert turn.usage.input_tokens == 2120, turn.usage
    assert turn.usage.cached_tokens == 1800 and turn.usage.cache_write_tokens == 200
    sent = c.client.messages.kw
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent["messages"][-1]["content"][-1].get("cache_control"), "no rolling marker"


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("determinism: PASS")
