"""M18 -- ask_user (spec PLN-3, TOOL-5; walkthrough sections 13, 15).

    stream-json   an option, the person's own words, a dismissal: each reaches
                  the model as the tool result, recorded as question_answered;
                  the question lines validate against hx.stream/1
    P6            the tool is absent from a headless session's tool list and
                  present with --permission-prompt stdio
    interrupt     an interrupt while the question waits is repaired like any
                  tool call (M11), and the trace replays
    routing       a question_response for no waiting question is bad input
    line mode     a number, or the person's own words, from the next line

The scripted provider and the CLI's test bed. Free.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                                      # noqa: E402
from evals.bed import Bed                                        # noqa: E402
from evals.schemas.validate import load, validate                # noqa: E402

STREAM = load("hx.stream.1.json")
ASK = {"name": "ask_user", "args": {"question": "Round half-even or half-up?",
                                    "options": ["Half-even", "Half-up"]}}
SCRIPT = [{"calls": [ASK]}, {"text": "going with it"}]
STDIO = ("-p", "--output-format", "stream-json", "--input-format", "stream-json",
         "--permission-prompt", "stdio")


def _answer(response: dict):
    bed = Bed(script=SCRIPT)
    p = bed.start(*STDIO)
    p.send({"type": "user", "text": "total the report"})
    q = p.wait_for(lambda o: o.get("type") == "question_request")
    p.send({"type": "question_response", "id": q["id"], **response})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.close_stdin()
    run = p.finish()
    assert run.code == 0, run.stderr
    return q, run


def test_an_option():
    from core.replay import replay
    q, run = _answer({"choice": 1})
    validate(q, STREAM["$defs"]["question_request"])
    assert (q["kind"], q["question"], q["options"]) == \
        ("question", "Round half-even or half-up?", ["Half-even", "Half-up"]), q
    rec = read(run.trace)
    end = rec.of("tool_call_end")[0]
    assert end["ok"] and end["output"] == "The user chose: Half-even", end
    (a,) = rec.of("question_answered")
    assert (a["choice"], a["chars"], a["answered"]) == (1, 0, "person"), a
    res = asyncio.run(replay(run.trace))
    assert res.ok, res.report()


def test_the_persons_own_words():
    _, run = _answer({"choice": None, "text": "half-even, like the bank"})
    end = read(run.trace).of("tool_call_end")[0]
    assert end["output"] == "The user answered in their own words: half-even, like the bank"
    (a,) = read(run.trace).of("question_answered")
    assert (a["choice"], a["chars"]) == (None, len("half-even, like the bank"))


def test_a_dismissal_tells_the_model_to_decide():
    _, run = _answer({"choice": None})
    end = read(run.trace).of("tool_call_end")[0]
    assert (end["ok"], end["error_kind"]) == (False, "dismissed"), end
    assert "Decide yourself" in end["output"]


def test_an_out_of_range_choice_is_not_an_option():
    _, run = _answer({"choice": 7, "text": ""})
    assert read(run.trace).of("tool_call_end")[0]["error_kind"] == "dismissed"


def test_absent_headless_present_with_stdio():
    bed = Bed(script=[{"text": "ok"}])
    head = bed.run("-p", "hi", "--output-format", "stream-json")
    assert "ask_user" not in head.lines[0]["tools"] and "todo" in head.lines[0]["tools"]
    p = bed.start(*STDIO)
    init = p.wait_for(lambda o: o.get("type") == "init")
    p.close_stdin()
    p.finish()
    m19 = [t for t in init["tools"] if t not in ("agent", "stop_task", "web_fetch")]   # M20's, M21's after
    assert m19[-3:] == ["exit_plan", "todo", "ask_user"], init["tools"]
    # A headless model that calls it anyway gets an ordinary unknown-tool error.
    bed = Bed(script=SCRIPT)
    r = bed.run("-p", "hi", "--output-format", "json")
    end = read(r.trace).of("tool_call_end")[0]
    assert not end["ok"] and not read(r.trace).of("question_answered"), end


def test_an_interrupt_while_the_question_waits():
    from core.replay import replay
    bed = Bed(script=[{"calls": [ASK, {"name": "list_dir", "args": {"path": "."}}]},
                      {"text": "after"}])
    p = bed.start(*STDIO)
    p.send({"type": "user", "text": "one"})
    p.wait_for(lambda o: o.get("type") == "question_request")
    p.send({"type": "interrupt"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.send({"type": "user", "text": "two"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.close_stdin()
    run = p.finish()
    assert run.code == 0, run.stderr
    rec = read(run.trace)
    (i,) = rec.of("interrupted")
    assert i["at"] == "tools" and len(i["repaired"]) == 2, i
    assert rec.of("tool_call_end")[0]["error_kind"] == "interrupted"
    assert not rec.of("question_answered")
    res = asyncio.run(replay(run.trace))
    assert res.ok, res.report()



def test_an_answer_that_crosses_an_interrupt_is_dropped_not_fatal():
    """The live run (L12) found it: a client answered a permission request just
    after its interrupt had cancelled the ask -- the two crossed on the wire --
    and hx ended the whole session as bad_input. An id hx sent and settled is
    dropped; an id it never sent is still bad input."""
    bed = Bed(script=[{"calls": [{"name": "bash", "args": {"cmd": "touch made.txt"}}]},
                      {"text": "after"}, {"calls": [ASK]}, {"text": "asked"}, {"text": "last"}])
    p = bed.start(*STDIO)
    p.send({"type": "user", "text": "one"})
    req = p.wait_for(lambda o: o.get("type") == "permission_request")
    p.send({"type": "interrupt"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.send({"type": "permission_response", "id": req["id"], "allow": True})    # too late
    p.send({"type": "user", "text": "two"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.send({"type": "user", "text": "three"})
    q = p.wait_for(lambda o: o.get("type") == "question_request")
    p.send({"type": "interrupt"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.send({"type": "question_response", "id": q["id"], "choice": 1})           # too late
    p.send({"type": "user", "text": "four"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.close_stdin()
    run = p.finish()
    assert run.code == 0 and run.result["exchanges"] == 4, (run.code, run.result, run.stderr[-300:])
    assert not (bed.ws / "made.txt").exists()

def test_a_response_to_no_question_is_bad_input():
    bed = Bed(script=[{"text": "ok"}])
    p = bed.start(*STDIO)
    p.send({"type": "question_response", "id": "q_9", "choice": 1})
    p.close_stdin()
    run = p.finish()
    assert "no question 'q_9' is waiting" in run.stderr, run.stderr


def test_line_mode_takes_a_number_or_words():
    """Line mode (TUI-10): the question as numbered lines; the next line typed
    answers it. hx's own process: stdin a terminal, stdout a pipe."""
    import os
    import pty
    import subprocess
    import threading
    bed = Bed(script=[{"calls": [ASK]}, {"calls": [ASK]}, {"text": "done"}])
    master, slave = pty.openpty()
    p = subprocess.Popen(bed.argv("total the report"), stdin=slave, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=bed.env())
    os.close(slave)
    out: list[bytes] = []
    threading.Thread(target=lambda: out.extend(iter(lambda: p.stdout.read1(4096), b"")),
                     daemon=True).start()

    def wait(text: str, n: int) -> None:
        end = time.monotonic() + 20
        while b"".join(out).decode(errors="replace").count(text) < n:
            assert time.monotonic() < end, b"".join(out).decode(errors="replace")
            time.sleep(0.05)
    try:
        wait("? Round half-even or half-up?", 1)
        os.write(master, b"2\n")
        wait("? Round half-even or half-up?", 2)
        os.write(master, b"my own way\n")
        wait("end_turn", 1)
        os.write(master, b"\x04")
        p.wait(timeout=20)
    finally:
        if p.poll() is None:
            p.kill()
        os.close(master)
    text = b"".join(out).decode(errors="replace")
    assert "  1. Half-even" in text and "  2. Half-up" in text, text
    traces = sorted((bed.home / "projects").rglob("*.jsonl"))
    rec = read(traces[-1])
    outs = [e["output"] for e in rec.of("tool_call_end")]
    assert outs == ["The user chose: Half-up",
                    "The user answered in their own words: my own way"], outs


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"ask: PASS  ({time.monotonic() - t_all:.1f}s)")
