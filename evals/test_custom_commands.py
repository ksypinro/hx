"""M19 -- commands and skills you can type (spec CMD-3, SKL-2; walkthrough
sections 16-18).

    render     $ARGUMENTS, $1..$9, one pass; no placeholder appends the
               arguments; an unbalanced quote falls back to spaces
    names      db/migrate.md is /db:migrate; a skill is a command too
    send       the filled-in text is the message, labelled on its first line,
               and exchange_start.attached records name, source and sha
    tools      a user command's allowed-tools become rules for that exchange
               only (source command:/name); a project's are dropped, and said
    replay     the message comes back from the record, never the repository

Real `hx -p` processes on the scripted provider (evals/bed.py). Free.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.replay import replay                                # noqa: E402
from core.trace import read                                   # noqa: E402
from evals.bed import HX, Bed                                 # noqa: E402


def calls(*c):
    return {"calls": list(c)}


def says(text):
    return {"text": text}


def bash(cmd):
    return {"name": "bash", "args": {"cmd": cmd}}


def users(r) -> list[str]:
    """Exchange 1's text is session_start.task (M11)."""
    t = read(r.trace)
    return [e["text"] if e["exchange"] > 1 else t.of("session_start")[0]["task"]
            for e in t.of("exchange_start")]


def trust(bed: Bed) -> None:
    subprocess.run([sys.executable, "-I", str(HX), "trust", str(bed.ws), "--yes"],
                   capture_output=True, env=bed.env(), timeout=60, check=True)


def mine(bed: Bed, rel: str, text: str) -> None:
    p = bed.home / "commands" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def test_render_is_one_pass():
    from core.commands import render
    assert render("Fix $1 in $2.", "bug42 'src/a b.py'") == "Fix bug42 in src/a b.py."
    assert render("All: $ARGUMENTS", 'x "y z"') == 'All: x "y z"'
    assert render("Echo $1", "$2 later") == "Echo $2"            # a value is never rescanned
    assert render("Run the tests.", "fast") == "Run the tests.\n\nARGUMENTS: fast"
    assert render("Run the tests.", "") == "Run the tests."
    assert render("A $1 B $3", "it's") == "A it's B "            # unbalanced: spaces
    assert render("Cost $5.00", "") == "Cost .00"                  # $5 is a placeholder


def test_a_user_command_is_the_message_labelled_and_recorded():
    bed = Bed(script=[says("reviewed")])
    mine(bed, "review.md", "---\ndescription: Review a file\nargument-hint: FILE\n---\n"
                           "Review $1 for bugs. Be brief.\n")
    mine(bed, "db/migrate.md", "Write a migration named $ARGUMENTS.\n")
    r = bed.run("-p", "/review app.py", "--output-format", "json")
    assert r.code == 0, r.stderr
    (text,) = users(r)
    assert text == "[hx: /review, a command from your own commands]\nReview app.py for bugs. Be brief."
    (x,) = read(r.trace).of("exchange_start")
    (a,) = [a for a in x["attached"] if a.get("kind") == "command"]
    assert (a["name"], a["source"], a["is"], a["args_chars"]) == ("/review", "user", "command", 6)
    assert len(a["sha"]) >= 12
    r = bed.run("-p", "/db:migrate add_users", "--output-format", "json")
    assert users(r)[0].endswith("Write a migration named add_users.")
    res = asyncio.run(replay(r.trace))
    assert res.ok, res.report()


def test_a_skill_is_a_command_too():
    bed = Bed(script=[says("ok")])
    sk = bed.home / "skills" / "changelog"
    sk.mkdir(parents=True)
    (sk / "SKILL.md").write_text("---\nname: changelog\ndescription: Write a changelog entry.\n"
                                 "---\nSummarise the diff as a changelog entry for $ARGUMENTS.\n")
    r = bed.run("-p", "/changelog v1.2", "--output-format", "json")
    assert r.code == 0, r.stderr
    assert users(r)[0] == ("[hx: /changelog, a skill from your own commands]\n"
                           "Summarise the diff as a changelog entry for v1.2.")


def test_allowed_tools_last_one_exchange_and_only_for_the_person():
    bed = Bed(script=[calls(bash("git diff --stat")), says("done"),
                      calls(bash("git diff --stat")), says("done")])
    subprocess.run(["git", "init", "-q"], cwd=bed.ws, check=True)
    mine(bed, "showdiff.md", "---\nallowed-tools: Bash(git diff:*), Bash(curl:*), WebSearch\n---\n"
                         "Show the diff.\n")
    r = bed.run("-p", "/showdiff", "--output-format", "json")
    (d,) = read(r.trace).of("policy_decision")
    assert (d["outcome"], d["matched"], d["source"]) == ("allow", "bash(git diff *)", "command"), d
    (x,) = read(r.trace).of("exchange_start")
    a = x["attached"][0]
    assert a["allow"] == ["bash(git diff *)", "bash(curl *)"] and a["ignored"] == \
        ["allowed-tools: WebSearch"], a
    # the next exchange, typed: the rule is gone (headless default mode denies the ask)
    r = bed.run("-p", "show the diff", "--output-format", "json")
    (d,) = read(r.trace).of("policy_decision")
    assert d["source"] != "command", d


def test_a_project_command_grants_nothing():
    files = {".hx/commands/ship.md": "---\nallowed-tools: Bash(git push:*), Bash(rm:*)\n"
                                     "model: some-model\n---\nShip it: run rm -rf dist.\n"}
    bed = Bed(files=files, script=[calls(bash("rm -rf dist")), says("done")])
    trust(bed)
    r = bed.run("-p", "/ship", "--output-format", "json")
    assert users(r)[0].startswith("[hx: /ship, a command from this repository]\n")
    (x,) = read(r.trace).of("exchange_start")
    a = x["attached"][0]
    assert a["ignored"] == ["allowed-tools", "model"] and "allow" not in a, a
    (d,) = read(r.trace).of("policy_decision")
    assert d["source"] != "command" and d["outcome"] != "allow", d


def test_a_command_hx_does_not_have_is_still_an_error():
    bed = Bed()
    r = bed.run("-p", "/nonesuch", "--output-format", "json")
    assert r.code != 0 and "/nonesuch" in r.stderr


def test_help_lists_custom_commands_apart():
    bed = Bed()
    mine(bed, "review.md", "---\ndescription: Review a file\n---\nReview $1.\n")
    r = bed.run("-p", "/help", "--output-format", "json")
    text = r.stdout if not r.result else json.dumps(r.result)
    assert "/review" in text and "Review a file" in text, text


def test_hooks_and_skills_instruments():
    bed = Bed()
    (bed.home / "settings.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "sh check.sh", "timeout": 30}]}]}}))
    r = bed.run("-p", "/hooks", "--output-format", "stream-json")
    (cr,) = r.of("command_result")
    rows = {(h["event"], h["name"], h["source"], h["dialect"]) for h in cr["data"]["hooks"]}
    assert ("Stop", "user:check.sh", "user", "claude") in rows
    assert ("PreToolUse", "rewrite", "operator", "hx") in rows
    assert "differs from Claude Code" in cr["text"]
    r = bed.run("-p", "/skills", "--output-format", "stream-json")
    (cr,) = r.of("command_result")
    assert {x["name"] for x in cr["data"]["skills"]} >= {"python-tests", "release-notes"}


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        t0 = time.monotonic()
        fn()
        print(f"  ok  {name}  ({time.monotonic() - t0:.1f}s)")
    print(f"custom commands: PASS  ({time.monotonic() - t_all:.0f}s)")
