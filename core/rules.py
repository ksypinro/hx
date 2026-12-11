"""M13 -- the rule grammar (spec PRM-2, PRM-4; M13 walkthrough section 10).

    rule       :=  TOOL  |  TOOL "(" spec ")"
    TOOL       :=  bash | read_file | edit_file | grep | list_dir | skill | search
                   | web_fetch | agent | mcp__SERVER | mcp__SERVER__TOOL-GLOB
                   (M21: mcp__github, mcp__github__*, mcp__github__get_*)
                   edit_file covers write_file, as Claude Code's Edit covers Write
    bash spec  :=  WORDS            exactly these words
                |  WORDS " *"       these words, then anything   (Claude Code's "WORDS:*" too)
                |  "*"              every command: a whole-tool rule
    path spec  :=  GLOB             relative to the workspace; "~/..." home; "//..." absolute
                   **  any depth    *  one segment    ?  one character    "dir/" = "dir/**"
    web_fetch  :=  "domain:" HOST   that host (M21)
                |  "domain:*." HOST its subdomains, not HOST itself

A rule matches what will RUN: a bash command node after the parser and with
its wrappers removed, or a path after symlinks and `..` are resolved. Matching
a rule against the raw string would be M3's original mistake again -- a check
about the string, not about what executes.

Book: 1.7 (the policy engine: permission rules).
"""
from __future__ import annotations

import difflib
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

TOOLS = {"bash", "read_file", "edit_file", "grep", "list_dir", "skill", "search",
         "web_fetch", "agent"}
# PR-9: a permissions block copied from a Claude Code settings file works.
ALIASES = {"Bash": "bash", "Read": "read_file", "Edit": "edit_file", "Write": "edit_file",
           "MultiEdit": "edit_file", "write_file": "edit_file", "Grep": "grep",
           "Glob": "list_dir", "LS": "list_dir", "WebFetch": "web_fetch", "Agent": "agent",
           "Task": "agent"}
RULE = re.compile(r"^(?P<tool>[A-Za-z_][A-Za-z0-9_*-]*)(?:\((?P<spec>.*)\))?$", re.S)
JOINERS = {"&&", "||", ";", "|", "&", "|&"}
WHOLE = {"", "*", "**", "/**"}


class RuleError(ValueError):
    """A rule that does not parse. core/settings.py adds the file and key."""


@dataclass(frozen=True)
class Rule:
    tool: str
    raw: str
    words: tuple[str, ...] | None = None      # bash
    prefix: bool = False                      # bash: ends in " *"
    glob: re.Pattern | None = None            # path tools: matched against the REAL path
    source: str = "builtin"                   # which layer -- reported, never decisive (P2)
    path: str | None = None                   # which file -- reported (P8)
    name_glob: re.Pattern | None = None       # M21: over the tool's qualified name

    @property
    def whole_tool(self) -> bool:
        return self.words is None and self.glob is None and self.name_glob is None

    def to_json(self) -> dict:
        return {"rule": self.raw, "source": self.source}


def parse(text: str, *, source: str = "builtin", path: str | None = None,
          anchor=None) -> Rule:
    if not isinstance(text, str):
        raise RuleError(f"{text!r} is not a string")
    m = RULE.match(text.strip())
    if not m:
        raise RuleError(f"{text!r} is not Tool or Tool(spec)")
    tool = ALIASES.get(m["tool"], m["tool"])
    spec = m["spec"]
    base = dict(tool=tool, raw=text.strip(), source=source, path=path)
    if tool.startswith("mcp__"):
        return _mcp(tool, spec, base)
    if "*" in tool or "-" in tool:
        raise RuleError(f"{text!r}: only an MCP rule (mcp__SERVER__TOOL) may glob a name")
    if tool not in TOOLS:
        near = difflib.get_close_matches(m["tool"], [*TOOLS, *ALIASES], n=1)
        raise RuleError(f"unknown tool {m['tool']!r}"
                        + (f"; did you mean {near[0]!r}?" if near else ""))
    if spec is None or spec.strip() in WHOLE:
        return Rule(**base)                                   # every call of the tool
    s = spec.strip()
    if tool == "bash":
        prefix = s.endswith((" *", ":*"))
        try:
            words = tuple(shlex.split(s[:-2] if prefix else s))
        except ValueError as exc:                             # an unclosed quote
            raise RuleError(f"{text!r}: {exc}")
        if not words:
            return Rule(**base)
        if JOINERS & set(words):
            raise RuleError(f"{text!r}: one command per rule -- a rule matches one "
                            "command node, and the shell joins nodes")
        return Rule(**base, words=words, prefix=prefix)
    if tool == "web_fetch":
        return _domain(s, base)                               # M21
    if tool in ("agent", "skill", "search"):
        # Parsed today, matched by name when those tools take specs.
        return Rule(**base, glob=re.compile(re.escape(s)))
    return Rule(**base, glob=glob_re(s, anchor if anchor is not None else Path(".")))


def _mcp(tool: str, spec, base: dict) -> Rule:
    """M21: mcp__S (every tool of S), mcp__S__* (the same), mcp__S__GLOB."""
    if spec is not None and spec.strip() not in WHOLE:
        raise RuleError(f"{base['raw']!r}: an MCP rule names tools; it takes no (spec)")
    parts = tool.split("__")                  # ["mcp", server] or ["mcp", server, tool-glob]
    if len(parts) == 2 and parts[1] and "*" not in parts[1]:
        pat = re.escape(tool) + "__.+"        # mcp__github: every tool of the server
    elif len(parts) == 3 and parts[1] and parts[2] and "*" not in parts[1]:
        pat = "".join(".*" if ch == "*" else re.escape(ch) for ch in tool)
    else:
        raise RuleError(f"{base['raw']!r}: write mcp__SERVER, mcp__SERVER__* or mcp__SERVER__TOOL")
    return Rule(**base, name_glob=re.compile(pat))


def _domain(spec: str, base: dict) -> Rule:
    """M21: web_fetch(domain:H) or web_fetch(domain:*.H)."""
    s = spec.strip()
    if not s.startswith("domain:") or len(s) == 7:
        raise RuleError(f"{base['raw']!r}: web_fetch takes domain:HOST or domain:*.HOST")
    host = s[7:].strip().lower().rstrip(".")
    if not re.fullmatch(r"(\*\.)?[a-z0-9.-]+", host) or "*" in host[2:]:
        raise RuleError(f"{base['raw']!r}: {host!r} is not a host name")
    pat = (r"(?:[a-z0-9-]+\.)+" + re.escape(host[2:])) if host.startswith("*.") else re.escape(host)
    return Rule(**base, glob=re.compile(pat))   # *.python.org: subdomains, not python.org


def matches(r: Rule, u) -> bool:
    """u is a permissions.Unit: one bash node, or one path-tool call."""
    if r.name_glob is not None:               # M21: names, not tools, are compared
        return r.name_glob.fullmatch(u.tool) is not None
    if r.tool != u.tool:
        return False
    if r.whole_tool:
        return True
    if u.tool == "web_fetch":
        host = getattr(u, "host", None)
        return host is not None and r.glob.fullmatch(host) is not None
    if r.words is not None:
        n = len(r.words)
        return tuple(u.words[:n]) == r.words if r.prefix else tuple(u.words) == r.words
    return u.path is not None and r.glob.fullmatch(str(u.path)) is not None


def glob_re(spec: str, ws) -> re.Pattern:
    """gitignore-flavoured: ** any depth, * one segment, ? one character."""
    if spec.startswith("//"):
        base, pat = "", spec[1:]                              # //etc/hosts -> /etc/hosts
    elif spec.startswith("~/"):
        base, pat = str(Path.home().resolve()), spec[1:]
    else:
        base, pat = str(Path(ws).resolve()), "/" + spec.removeprefix("./")
    if pat.endswith("/"):
        pat += "**"
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("/**/", i):
            out, i = out + "(?:/.*)?/", i + 4
        elif pat.startswith("/**", i) and i + 3 == len(pat):
            out, i = out + "(?:/.*)?", i + 3
        elif pat.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pat[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pat[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pat[i]), i + 1
    return re.compile(re.escape(base) + out)


def strip_wrappers(words: list[str]) -> list[str]:
    """timeout/nice/nohup/time/`env NAME=V` run the command after them. Peel
    them off so rules AND the floor see that command: `timeout 5 sh -c x` runs
    sh. Anything unexpected -- `env -S`, `env -i`, an unknown flag -- is left
    alone, which leaves `env` itself on the floor (M3: indirection)."""
    words = list(words)
    while words:
        b = Path(words[0]).name
        if b in ("nohup", "time"):
            words = words[1:]
        elif b == "nice":
            if words[1:2] == ["-n"]:
                words = words[3:]
            elif len(words) > 1 and re.fullmatch(r"-\d+", words[1]):
                words = words[2:]
            else:
                words = words[1:]
        elif b == "timeout":
            rest = words[1:]
            while rest and rest[0].startswith("-"):           # -s KILL, -k 5, --foreground
                rest = rest[2:] if rest[0] in ("-s", "-k", "--signal", "--kill-after") \
                    else rest[1:]
            if not rest or not re.fullmatch(r"\d+(\.\d+)?[smhd]?", rest[0]):
                return words
            words = rest[1:]
        elif b == "env":
            rest = words[1:]
            if not rest or rest[0].startswith("-"):
                return words
            while rest and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", rest[0]):
                rest = rest[1:]
            if not rest:
                return words                                  # bare `env` prints the environment
            words = rest
        else:
            return words
    return words
