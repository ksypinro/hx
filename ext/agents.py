"""M20 (AGT-1, AGT-2) -- agent definitions.

An agent is a named shape for a child session: a system prompt, tools, a
permission mode, a model, a turn limit. Two are built in (`explore`,
`general`); others are Markdown files with frontmatter, in Claude Code's shape
under hx's names (PR-9), from ~/.hx/agents/ and -- once the folder is trusted
-- .hx/agents/ (core/extend.py checks trust; nothing here does).

The rule for every key (A4): a definition can make an agent do LESS, never
something else. Tools are cut to the parent's, `agent` is never granted (depth
stays 1, as in M7), the mode is the stricter of the definition's and the
parent's, turns are capped, and a project's `model` is recorded, not applied.
What a source could not grant is kept in `dropped` and shown by /agents.

Book: 2.4 (subagents).
"""
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path

from ext import claude_names as cn
from ext.skills import FRONTMATTER, NAME, frontmatter, tools_list

MAX_TURNS = 50
KNOWN = ("read_file", "write_file", "edit_file", "bash", "grep", "list_dir", "skill",
         "stop_task")
NEVER = frozenset({"agent", "search", "exit_plan", "todo", "ask_user"})
READ_ONLY = frozenset({"read_file", "grep", "list_dir"})
# Strictest first. `bypass` in a definition can therefore never loosen anything.
STRICT = {"plan": 0, "dontAsk": 1, "default": 2, "acceptEdits": 3, "bypass": 4}
INHERIT = {None, "", "inherit", "sonnet", "opus", "haiku"}
IGNORED_KEYS = ("skills", "memory", "mcpServers", "hooks", "isolation", "background",
                "color", "effort")


class AgentError(ValueError):
    pass


@dataclass(frozen=True)
class AgentDef:
    name: str
    description: str
    system: str                       # the body: the child's whole system prompt
    tools: tuple | None = None        # None: every tool the parent has
    disallowed: tuple = ()
    model: str | None = None          # None: the parent's
    mode: str | None = None           # None: the parent's
    max_turns: int = 30
    memory: bool = True               # HX.md and the git snapshot in the child's opening
    report: str = "text"              # "text", or "json": M7's schema, pointers checked
    source: str = "builtin"           # builtin | user | project
    path: str | None = None           # shown by /agents; never recorded (no host paths)
    sha: str = ""
    dropped: tuple = ()               # what this source could not grant, said once
    budget_tokens: int | None = None  # the child's own context budget; None: the parent's

    @property
    def read_only(self) -> bool:
        return self.tools is not None and set(self.tools) <= READ_ONLY

    def entry(self) -> dict:
        """What session_start records about it: enough for /agents, the
        opening listing and replay (E8) -- the body only for non-built-ins."""
        d = {"name": self.name, "source": self.source, "description": self.description,
             "tools": list(self.tools) if self.tools is not None else None,
             "mode": self.mode, "model": self.model, "max_turns": self.max_turns,
             "sha": self.sha}
        if self.dropped:
            d["dropped"] = list(self.dropped)
        return d

    def definition(self) -> dict:
        """The whole definition, for a child's session_start (E8): replay
        rebuilds a user's or a project's agent from the record, never the file."""
        d = asdict(self)
        d.pop("path", None)
        d["tools"] = list(self.tools) if self.tools is not None else None
        d["disallowed"] = list(self.disallowed)
        d["dropped"] = list(self.dropped)
        return d

    @classmethod
    def from_definition(cls, d: dict) -> "AgentDef":
        d = dict(d)
        d["tools"] = tuple(d["tools"]) if d.get("tools") is not None else None
        d["disallowed"] = tuple(d.get("disallowed") or ())
        d["dropped"] = tuple(d.get("dropped") or ())
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def parse(path: Path, source: str) -> AgentDef:
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8")
    m = FRONTMATTER.match(text)
    if not m:
        raise AgentError("no frontmatter: the file must start with a --- block")
    fm, body = frontmatter(m.group(1)), text[m.end():].strip()
    name = str(fm.get("name") or Path(path).stem)
    if not NAME.fullmatch(name):
        raise AgentError(f"name {name!r}: lowercase letters, digits and hyphens only")
    if not str(fm.get("description") or "").strip():
        raise AgentError("no description: the model chooses an agent by it")
    if not body:
        raise AgentError("no body: the body is the agent's system prompt")
    dropped = [f"{k}: not used by hx" for k in IGNORED_KEYS if k in fm]
    tools = None
    if fm.get("tools"):
        keep = []
        for t in tools_list(fm["tools"]):
            hx = cn.FROM.get(t, t)                     # Read -> read_file, Bash -> bash
            if hx in NEVER:
                dropped.append(f"tools: {t} (an agent cannot start agents or plan for you)")
            elif hx not in KNOWN:
                dropped.append(f"tools: {t} (hx has no such tool)")
            elif hx not in keep:
                keep.append(hx)
        tools = tuple(keep)
    mode = fm.get("permissionMode") or None
    mode = {v: k for k, v in cn.MODE.items()}.get(mode, mode)   # bypassPermissions -> bypass
    if mode is not None and mode not in STRICT:
        raise AgentError(f"permissionMode {fm['permissionMode']!r} is not a mode")
    model = None if fm.get("model") in INHERIT else str(fm["model"])
    if model and source == "project":
        dropped.append(f"model: {model} (recorded, not applied: a repository does not "
                       "choose what you pay for)")
        model = None
    try:
        turns = int(fm.get("maxTurns") or 30)
    except (TypeError, ValueError):
        raise AgentError(f"maxTurns {fm.get('maxTurns')!r} is not a whole number")
    if turns < 1:
        raise AgentError("maxTurns must be at least 1")
    if turns > MAX_TURNS:
        dropped.append(f"maxTurns: {turns} (capped at {MAX_TURNS})")
    return AgentDef(name=name, description=str(fm["description"]).strip(), system=body,
                    tools=tools,
                    disallowed=tuple(cn.FROM.get(t, t)
                                     for t in tools_list(fm.get("disallowedTools") or "")),
                    model=model, mode=mode, max_turns=min(turns, MAX_TURNS),
                    source=source, path=str(path),
                    sha=hashlib.sha256(raw).hexdigest()[:12], dropped=tuple(dropped))


def strictest(*modes: str) -> str:
    return min((m for m in modes if m), key=lambda m: STRICT.get(m, STRICT["default"]))


def effective(d: AgentDef, parent_tools, parent_mode: str) -> tuple[tuple, str]:
    """A4, decided in one place: what this child may use, and how carefully.
    Tools are cut to the parent's; the mode is the stricter of the two."""
    parent_tools = tuple(parent_tools)
    want = d.tools if d.tools is not None else parent_tools
    tools = tuple(t for t in want
                  if t in parent_tools and t not in NEVER and t not in d.disallowed)
    return tools, strictest(parent_mode, d.mode or parent_mode)


# ---------- the built-ins ----------------------------------------------------------

def _builtins() -> dict[str, AgentDef]:
    from ext.subagent import SEARCH_SYSTEM
    explore = AgentDef(
        name="explore",
        description=("Read-only: finds and reads code, answers one question with file "
                     "and line pointers. Several run at the same time."),
        system=SEARCH_SYSTEM, tools=("grep", "list_dir", "read_file"),
        max_turns=12, memory=False, report="json", budget_tokens=40_960)
    general = AgentDef(
        name="general",
        description="Your tools, for one self-contained piece of work. Runs alone.",
        system=GENERAL_SYSTEM, tools=None, max_turns=30, memory=True, report="text")
    return {"explore": explore, "general": general}


GENERAL_SYSTEM = """You are an agent working inside a code workspace on ONE task
handed to you by another agent. You see nothing of its conversation: the brief
is all you have. Do the task with your tools, checking your work as you go.

When you are done, reply WITHOUT a tool call, in under 300 words: what you
changed (files and what in them), what you checked and how, and anything you
did not do or could not verify. The other agent reads only this reply."""

BUILTINS = _builtins()


def listing(defs: dict[str, AgentDef]) -> str:
    """The opening message's list of agents a person defined (E5): the tool's
    own words name only the built-ins, so they are the same in every project
    and the prefix is shared. A project's description is a repository's text:
    labelled as such."""
    return listing_entries([d.entry() for d in defs.values()])


def listing_entries(entries) -> str:
    """listing(), from the recorded entries (replay rebuilds the same bytes)."""
    others = [x for x in entries if x.get("source") in ("user", "project")]
    if not others:
        return ""
    lines = ["[hx: agents you can start with the agent tool, besides explore and general:]"]
    for x in sorted(others, key=lambda x: (x.get("source") != "user", x["name"])):
        who = "yours" if x.get("source") == "user" else "from this repository"
        ro = (", read-only" if x.get("tools") is not None and set(x["tools"]) <= READ_ONLY
              else "")
        lines.append(f"- {x['name']} ({who}{ro}): {str(x.get('description', ''))[:200]}")
    return "\n".join(lines)
