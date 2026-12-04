"""M13 -- the rule grammar suite (spec PRM-2, PRM-4; walkthrough section 10).

At least 40 cases: parsing, errors that say why, words not characters,
wrappers, globs, resolved paths and symlinks, and Claude Code's spellings.
Pure: no processes, no network, under a second.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.permissions import Unit                     # noqa: E402
from core.rules import RuleError, matches, parse, strip_wrappers   # noqa: E402
from core.sandbox import Sandbox                       # noqa: E402

# (rule, command, matches?) -- commands go through the parser and the wrapper
# stripping, exactly as the gate does.
BASH = [
    ("bash(npm run test *)", "npm run test -- -k foo", True),
    ("bash(npm run test *)", "npm run test", True),                 # * may be empty
    ("bash(npm run test *)", "npm run testing", False),             # words, not characters
    ("bash(npm run test *)", "npm run", False),
    ("bash(npm test)", "npm test", True),
    ("bash(npm test)", "npm test --watch", False),                  # exact
    ("bash(npm run test *)", "\"npm\" run 'test'", True),           # quotes removed, as by the shell
    ("bash(npm test *)", "timeout 5 npm test", True),               # PRM-4's acceptance case
    ("bash(npm test *)", "timeout -s KILL 5 npm test", True),
    ("bash(npm test *)", "nice -n 10 npm test", True),
    ("bash(npm test *)", "nohup npm test", True),
    ("bash(npm test *)", "env CI=1 npm test", True),
    ("bash(npm test *)", "CI=1 npm test", True),                    # an assignment is not a word
    ("bash(git log *)", "git -C sub log", False),                   # rules are prefixes
    ("bash(git log *)", "git log --oneline -5", True),
    ("Bash(npm run test:*)", "npm run test -- -k foo", True),       # Claude Code's older spelling
    ("Bash(npm run test *)", "npm run test", True),                 # Claude Code's tool name
    ("bash", "rm -rf build", True),                                 # a whole-tool rule
    ("bash(*)", "anything at all", True),
    ("bash(sed -n *)", "sed -i s/a/b/ f", False),
    ("bash(sed -n *)", "sed -n '1e rm -rf ~'", True),               # a prefix narrows the command, not its power
    ("bash(python3 tools/gen.py *)", "python3 ./tools/gen.py", False),   # words are literal
]

# (rule, path relative to the workspace, matches?) -- matched on the RESOLVED path
PATHS = [
    ("edit_file(src/**)", "src/app/main.py", True),
    ("edit_file(src/**)", "src", True),
    ("edit_file(src/)", "src/a.py", True),                          # dir/ = dir/**
    ("edit_file(src/**)", "srcs/a.py", False),
    ("edit_file(src/**)", "src/../config/prod.yml", False),         # .. resolved first
    ("edit_file(src/**)", "link.yml", False),                       # a symlink into config/
    ("edit_file(*.md)", "docs/guide.md", False),                    # * is one segment
    ("edit_file(*.md)", "README.md", True),
    ("edit_file(**/*.md)", "docs/guide.md", True),
    ("edit_file(**/*.md)", "README.md", True),
    ("edit_file(docs/?.md)", "docs/a.md", True),
    ("edit_file(docs/?.md)", "docs/ab.md", False),
    ("Write(src/**)", "src/new.py", True),                          # Write is edit_file
    ("Edit(src/**)", "src/new.py", True),
    ("read_file(secrets/**)", "secrets/k.txt", True),
    ("Read(secrets/**)", "secrets/k.txt", True),
    ("edit_file", "anything/at/all.py", True),
]

# (rule, part of the error)
BAD = [
    ("bash(npm test", "not Tool or Tool(spec)"),
    ("Bassh(npm test)", "did you mean"),
    ("bash(npm test && rm x)", "one command per rule"),
    ("bash(npm test | tee x)", "one command per rule"),
    ("bash(echo 'unclosed)", "No closing quotation"),
    ("frobnicate", "unknown tool"),
    ("", "not Tool or Tool(spec)"),
]


def _ws():
    td = Path(tempfile.mkdtemp())
    ws = td / "ws"
    (ws / "src" / "app").mkdir(parents=True)
    (ws / "config").mkdir()
    (ws / "config" / "prod.yml").write_text("x")
    (ws / "link.yml").symlink_to(ws / "config" / "prod.yml")
    return ws


def bash_unit(cmd: str) -> list:
    from core.shell import nodes
    return [Unit("bash", "exec", "t", words=tuple(strip_wrappers(n.words))) for n in nodes(cmd)]


def test_bash_rules_match_words():
    for rule, cmd, want in BASH:
        r = parse(rule)
        got = any(matches(r, u) for u in bash_unit(cmd))
        assert got == want, f"{rule} vs {cmd!r}: {got}, expected {want}"


def test_path_rules_match_resolved_paths():
    ws = _ws()
    box = Sandbox(ws)
    for rule, rel, want in PATHS:
        r = parse(rule, anchor=ws)
        real, _ = box.resolve(rel, write=True)
        tool = "read_file" if r.tool == "read_file" else "edit_file"
        got = matches(r, Unit(tool, "edit", "t", path=real))
        assert got == want, f"{rule} vs {rel}: {got}, expected {want}"


def test_home_and_absolute_anchors():
    r = parse("read_file(~/notes/*.md)")
    assert matches(r, Unit("read_file", "read", "t", path=Path.home().resolve() / "notes" / "a.md"))
    r = parse("read_file(//etc/hosts)")
    assert matches(r, Unit("read_file", "read", "t", path=Path("/etc/hosts")))
    assert not matches(r, Unit("read_file", "read", "t", path=Path("/etc/hostsx")))


def test_bad_rules_say_why():
    for rule, why in BAD:
        try:
            parse(rule)
        except RuleError as exc:
            assert why in str(exc), (rule, str(exc))
        else:
            raise AssertionError(f"{rule!r} parsed")


def test_whole_tool_detection():
    for rule in ("bash", "bash(*)", "edit_file(**)", "edit_file(/**)", "Bash()", "Edit"):
        assert parse(rule).whole_tool, rule
    for rule in ("bash(npm *)", "edit_file(src/**)", "bash(ls)"):
        assert not parse(rule).whole_tool, rule


def test_a_rule_names_one_tool():
    assert not matches(parse("bash(ls)"), Unit("read_file", "read", "t", path=Path("/x")))
    assert not matches(parse("read_file"), Unit("bash", "read", "t", words=("ls",)))


def test_later_tools_parse_today():
    for rule in ("web_fetch(domain:example.com)", "agent(explore)", "mcp__github__create_issue",
                 "mcp__github__*", "skill(deploy)"):
        parse(rule)


def test_wrappers_that_are_not_wrappers():
    assert strip_wrappers(["env"]) == ["env"]                       # prints the environment
    assert strip_wrappers(["env", "-i", "sh"]) == ["env", "-i", "sh"]   # left for the floor
    assert strip_wrappers(["timeout", "sh"]) == ["timeout", "sh"]   # no duration: not a wrapper
    assert strip_wrappers(["timeout", "5", "sh", "-c", "x"]) == ["sh", "-c", "x"]


if __name__ == "__main__":
    n = len(BASH) + len(PATHS) + len(BAD) + 3
    assert n >= 40, n
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"rules: PASS  ({n} grammar cases, {time.monotonic() - t_all:.1f}s)")
