"""The machine's identity never reaches a trace, or a fixture.

Found at M8: a coder shift ran `ls -la`, and the owner column carried the
local login name into traces/*.jsonl. Fixtures are made from traces, so the
name was one make_fixture away from being committed forever.

  1. Redaction at write time replaces the login name and the home directory
     in everything written: tool output, model text, nested args, the
     header, blobs, and events appended after the session ended.
  2. It replaces whole words only: a longer word that merely contains the
     name is someone else's text, and stays.
  3. make_fixture refuses a trace that still holds either -- or "/Users/" --
     in the trace, any session or subagent it carries, or any of their
     blobs. That is the seatbelt for a trace recorded before (1) existed.

The name and the home are read at runtime, never written down here: this
file is committed.
"""
import getpass
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import SCHEMA, Trace, append_event, read        # noqa: E402
from evals import make_fixture                                  # noqa: E402

USER = getpass.getuser()
HOME = str(Path.home())


def _named(text: str) -> bool:
    """The login name as a whole word -- what redaction promises to remove."""
    return re.search(rf"(?<!\w){re.escape(USER)}(?!\w)", text) is not None


def _ls_la() -> str:
    return ("total 16\n"
            f"drwxr-xr-x@  4 {USER}  staff  128 Nov 28 12:00 .\n"
            f"drwxr-xr-x@ 12 {USER}  staff  384 Nov 28 11:58 ..\n"
            f"-rw-r--r--@  1 {USER}  staff   42 Nov 28 12:00 notes.txt\n")


def _on_disk(td: str) -> str:
    """Every byte the trace layer wrote: the JSONL and every blob."""
    return "\n".join(p.read_text(encoding="utf-8")
                     for p in sorted(Path(td).rglob("*")) if p.is_file())


# ---------- 1-2: redaction at write time ----------------------------------------------

def test_ls_la_output_names_neither_the_user_nor_the_home():
    with tempfile.TemporaryDirectory() as td:
        t = Trace(root=td, provider="fake", model="fake", task_id=f"{HOME}/task.txt")
        t.emit("tool_call_start", tool="run_bash", args={"cmd": f"ls -la {HOME}/proj"})
        small = t.emit("tool_call_end", output=_ls_la() + f"{HOME}/proj\n")
        big = t.emit("tool_call_end", output=(_ls_la() * 40) + f"cwd: {HOME}")
        t.emit("model_response", text=f"The files in {HOME}/proj belong to {USER}.")
        append_event(t.path, "verdict", note=f"graded in {HOME}/hx by {USER}")

        assert "ref" in big["output"], "the long output should have become a blob"
        raw = _on_disk(td)
        assert not _named(raw), "the login name reached disk"
        assert HOME not in raw, "the home directory reached disk"
        assert "<user>" in small["output"] and "<home>/proj" in small["output"], small

        # Read back the way every consumer does, blobs resolved.
        s = read(t.path)
        text = "\n".join(s.text(e.get("output")) for e in s.of("tool_call_end"))
        assert not _named(text) and HOME not in text
        assert f"{USER}  staff" not in text and "<user>  staff" in text
        assert s.header["task_id"] == "<home>/task.txt", s.header


def test_a_longer_word_that_contains_the_name_is_left_alone():
    with tempfile.TemporaryDirectory() as td:
        t = Trace(root=td)
        e = t.emit("tool_call_end",
                   output=f"{USER}s-laptop x{USER}y {USER}_old {USER}.")
        assert e["output"] == f"{USER}s-laptop x{USER}y {USER}_old <user>.", e["output"]
        # A sibling of the home directory is not the home directory.
        sib = t.emit("tool_call_end", output=f"{HOME}x/a {HOME}/a {HOME}")
        assert sib["output"] == f"{HOME}x/a <home>/a <home>", sib["output"]


# ---------- 3: make_fixture's seatbelt ---------------------------------------------------

def _blob(traces: Path, text: str) -> str:
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()
    (traces / "blobs").mkdir(parents=True, exist_ok=True)
    (traces / "blobs" / f"{h}.txt").write_text(text, encoding="utf-8")
    return h


def _session(traces: Path, sid: str, events: list[dict], **header) -> Path:
    """A trace written by hand, NOT through Trace, so redaction cannot help:
    this is what a trace recorded before redaction existed looks like."""
    lines = [{"type": "header", "schema": SCHEMA, "session": sid,
              "harness": "abc1234", **header}]
    lines += [{"seq": i, "ts": 0.0, "session": sid, **e}
              for i, e in enumerate(events, 1)]
    p = traces / f"{sid}.jsonl"
    p.write_text("".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")
    return p


def _out(text: str) -> dict:
    return {"type": "tool_call_end", "id": "c1", "output": text}


def _refused(src: Path, fixtures: Path, *expect: str) -> str:
    try:
        make_fixture.promote(src, "leaky", fixtures=fixtures)
    except SystemExit as exc:
        msg = str(exc)
    else:
        raise AssertionError(f"{src.name} was promoted with a leak in it")
    for want in expect:
        assert want in msg, msg
    assert not list(fixtures.rglob("*.*")), "a refused fixture left files behind"
    return msg


def test_make_fixture_promotes_a_clean_trace_with_its_children_and_blobs():
    """The positive control: the seatbelt refuses leaks, not fixtures."""
    with tempfile.TemporaryDirectory() as td:
        traces, fixtures = Path(td) / "traces", Path(td) / "fixtures"
        traces.mkdir()
        ref = _blob(traces, "clean output, owned by <user>, under <home>/proj\n" * 50)
        child = _session(traces, "kid", [_out({"ref": ref, "chars": 1, "preview": ""})],
                         parent="clean")
        src = _session(traces, "clean", [
            _out("drwxr-xr-x@ 4 <user> staff 128 ."),
            {"type": "subagent_return", "child": child.stem}])
        dst = make_fixture.promote(src, "clean_fixture", fixtures=fixtures)
        assert dst == fixtures / "clean_fixture.jsonl" and dst.exists()
        assert (fixtures / "kid.jsonl").exists()
        assert (fixtures / "blobs" / f"{ref}.txt").exists()


def test_make_fixture_refuses_a_trace_that_names_the_user():
    with tempfile.TemporaryDirectory() as td:
        traces, fixtures = Path(td) / "traces", Path(td) / "fixtures"
        traces.mkdir()
        src = _session(traces, "named", [_out(_ls_la())])
        msg = _refused(src, fixtures, "named.jsonl", "login name")
        assert not _named(msg), "the refusal should not echo the name it refused"


def test_make_fixture_refuses_a_blob_that_holds_the_home():
    with tempfile.TemporaryDirectory() as td:
        traces, fixtures = Path(td) / "traces", Path(td) / "fixtures"
        traces.mkdir()
        ref = _blob(traces, f"cwd: {HOME}/proj\n" + "x" * 3000)
        src = _session(traces, "blobbed", [_out({"ref": ref, "chars": 3000, "preview": ""})])
        _refused(src, fixtures, f"{ref}.txt", "home directory")


def test_make_fixture_refuses_a_subagent_that_holds_a_users_path():
    with tempfile.TemporaryDirectory() as td:
        traces, fixtures = Path(td) / "traces", Path(td) / "fixtures"
        traces.mkdir()
        _session(traces, "child", [_out("see /Users/example/notes.txt")], parent="parent")
        src = _session(traces, "parent", [{"type": "subagent_return", "child": "child"}])
        _refused(src, fixtures, "child.jsonl", "/Users/")


def test_make_fixture_refuses_a_run_whose_shift_has_a_leaky_child_blob():
    """M8: run -> shift -> subagent -> blob. Every level is checked, not
    just the trace named on the command line."""
    with tempfile.TemporaryDirectory() as td:
        traces, fixtures = Path(td) / "traces", Path(td) / "fixtures"
        traces.mkdir()
        ref = _blob(traces, _ls_la() * 30)
        _session(traces, "kid", [_out({"ref": ref, "chars": 1, "preview": ""})], parent="shift1")
        _session(traces, "shift1", [{"type": "subagent_return", "child": "kid"}])
        src = _session(traces, "run", [{"type": "shift_end", "session": "shift1"}], kind="run")
        _refused(src, fixtures, f"{ref}.txt", "login name")


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("trace redaction: PASS")
