"""M7 -- skills: capability by progressive disclosure (curriculum 2.3).

Level 1  name + description, in the system prompt, on every call. The whole
         activation surface: the model decides from this line alone.
Level 2  the SKILL.md body, returned by the `skill` tool when the model asks.
Level 3  other files in the skill, returned by the same tool, on request.
Level 4  files under scripts/, RUN in the sandbox; their output enters the
         context and their source never does.

Everything here is configuration: discovered before turn 1, recorded in
session_start (names and hashes, never paths), identical on every turn. A
loaded body arrives as a tool result at the end of the history, so loading a
skill never moves the cached prefix.

M19 (SKL-1): skills come from three places, most trusted first -- the
operator's directory, the user's ~/.hx/skills, and a TRUSTED project's
.hx/skills (core/extend.py checks trust; nothing here reads a workspace on
its own). Names are claimed in that order; a loser is reported, never loaded.
The operator listing stays in the system prompt, byte for byte; the user's
and the project's are listed in the opening message (E5), so a project's
skills never move another project's cached prefix.
"""
from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from core.extension import Extension
from core.protocol import ToolSpec
from core.sandbox import Sandbox
from core.tools import ToolResult
from core.tools.layer import _truncate

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NAME, MAX_DESC, MAX_BODY_LINES = 64, 1024, 500
MAX_TEXT = 16_000                       # one Level-2 or Level-3 result
FRONTMATTER = re.compile(r"---\n(.*?)\n---\n", re.S)
RUNNERS = {".py": "python3", ".sh": "bash"}
MOUNT = "/skills"                       # where the docker backend sees them
WORKSPACE_SKILL_DIRS = (".hx/skills", ".claude/skills")
SOURCE_ORDER = {"operator": 0, "user": 1, "project": 2}
USER_MOUNT = "/skills-user"             # M19: the user's root, beside the operator's
# The operator's skills: skills/ in a checkout, the hx_skills package in an
# install (M22, pyproject.toml's package-dir). Recorded as {name, sha}, never
# by path, so where they live does not reach a trace.
from core.buildinfo import operator_dir   # noqa: E402
OPERATOR_DIR = operator_dir("skills")


class SkillError(ValueError):
    """A skill that cannot be loaded. Raised at startup, never skipped."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    root: Path            # the folder; never shown to the model or the trace
    body: str
    sha: str              # every file in the folder, so replay can tell
    source: str = "operator"                   # M19: operator | user | project
    allowed_tools: tuple[str, ...] = ()        # M19: recorded; acted on by SKL-3 (P2)
    model_invocable: bool = True               # M19: disable-model-invocation: true -> False
    argument_hint: str = ""


def frontmatter(block: str) -> dict:
    """`key: value` lines, plus `  - item` lines that extend the key above them
    into a list. The YAML people actually write in SKILL.md; nothing more.
    Unknown keys are kept and ignored: a file copied from Claude Code loads."""
    meta, last = {}, None
    for line in block.splitlines():
        if line.lstrip().startswith("- ") and last is not None:
            prev = meta[last] if isinstance(meta[last], list) else ([meta[last]] if meta[last] else [])
            meta[last] = prev + [line.lstrip()[2:].strip()]
            continue
        key, sep, value = line.partition(":")       # first colon only: the
        if sep and not line.startswith((" ", "\t")):  # description contains more
            last = key.strip()
            meta[last] = value.strip()
    return meta


def tools_list(v) -> tuple[str, ...]:
    if isinstance(v, list):
        return tuple(str(t).strip() for t in v if str(t).strip())
    return tuple(t.strip() for t in str(v or "").split(",") if t.strip())


def folder_sha(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(f for f in root.rglob("*") if f.is_file()
                    and "__pycache__" not in f.parts):
        h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes())
    return h.hexdigest()[:16]


def parse(root: Path) -> Skill:
    md = root / "SKILL.md"
    text = md.read_text(encoding="utf-8")
    m = FRONTMATTER.match(text)
    if not m:
        raise SkillError(f"{root.name}: SKILL.md must start with a --- frontmatter block")
    meta = frontmatter(m.group(1))
    name, desc = str(meta.get("name", "")), str(meta.get("description", ""))
    if not NAME.fullmatch(name) or len(name) > MAX_NAME or name != root.name:
        raise SkillError(f"{root.name}: name must be [a-z0-9-], <= {MAX_NAME} chars, "
                         f"and equal the folder name (got {name!r})")
    if not desc or len(desc) > MAX_DESC:
        raise SkillError(f"{name}: description must be 1-{MAX_DESC} characters")
    body = text[m.end():].strip()
    if len(body.splitlines()) > MAX_BODY_LINES:
        raise SkillError(f"{name}: body is over {MAX_BODY_LINES} lines; move detail "
                         f"into reference files the body points to")
    return Skill(name, desc, root.resolve(), body, folder_sha(root),
                 allowed_tools=tools_list(meta.get("allowed-tools", "")),
                 model_invocable=str(meta.get("disable-model-invocation", "")).lower() != "true",
                 argument_hint=str(meta.get("argument-hint", "")))


def discover(roots) -> list[Skill]:
    found: dict[str, Skill] = {}
    for base in roots:
        for md in sorted(Path(base).glob("*/SKILL.md")):
            s = parse(md.parent)
            if s.name in found:
                raise SkillError(f"two skills are named {s.name!r}")
            found[s.name] = s
    return [found[k] for k in sorted(found)]          # sorted: a stable prefix


def discover_sources(roots) -> tuple[list[Skill], list[dict]]:
    """M19: [(source, dir), ...], most trusted first. Within a root a duplicate
    is still M7's error (a person wrote two of the same thing); across roots
    the first claim wins and the loser is reported (E7). A missing directory
    is simply empty: ~/.hx/skills need not exist."""
    from dataclasses import replace
    found: dict[str, Skill] = {}
    shadowed: list[dict] = []
    for source, base in roots:
        here = discover([base]) if Path(base).is_dir() else []
        for s in here:
            if s.name in found:
                shadowed.append({"kind": "skill", "name": s.name, "source": source,
                                 "sha": s.sha, "by": found[s.name].source})
                continue
            found[s.name] = replace(s, source=source)
    return (sorted(found.values(), key=lambda s: (SOURCE_ORDER[s.source], s.name)),
            shadowed)


LISTING_HEAD = (
    "Skills: task-specific instructions, shown here only by name and "
    "description. Before your FIRST other tool call, load every skill whose "
    "description matches the task (skill tool); if none matches, do not load one.")


def listing(skills: list[Skill]) -> str:
    return LISTING_HEAD + "\n" + "\n".join(f"- {s.name}: {s.description}" for s in skills)


MORE_HEAD = ("More skills, from your own skills directory and this repository. Load "
             "them with the skill tool, exactly like the skills in the system prompt.")
FORMS = ("full", "first_sentence", "names")


def more_listing(entries: list[dict], budget_tokens: int, form: str | None = None
                 ) -> tuple[str, str]:
    """(text, form) for the opening message (E5): the user's and the project's
    skills, from the recorded config entries. `form` is given by replay, from
    the record; live, the first form that fits the budget is chosen."""
    from core.compact import estimate
    shown = [e for e in entries if e.get("source") in ("user", "project") and not e.get("hidden")]
    if not shown:
        return "", "none"

    def render(f: str) -> str:
        def desc(e):
            d = e.get("description") or ""
            return {"full": d, "names": "",
                    "first_sentence": (d.split(". ")[0].rstrip(".") + ".") if d else ""}[f]
        lines = [f"- {e['name']} ({e['source']})" + (f": {desc(e)}" if desc(e) else "")
                 for e in shown]
        return "<skills>\n" + MORE_HEAD + "\n" + "\n".join(lines) + "\n</skills>"

    for f in ([form] if form else FORMS):
        text = render(f)
        if form or estimate(text) <= budget_tokens or f == "names":
            return text, f
    return render("names"), "names"


def entry(s: Skill) -> dict:
    """What session_start records for one skill. Operator skills keep M7's
    {name, sha}, so every old trace rebuilds as before; the user's and the
    project's carry their source and description, so replay rebuilds the
    opening listing after the repository has changed or gone (E8)."""
    if s.source == "operator":
        return {"name": s.name, "sha": s.sha}
    return {"name": s.name, "sha": s.sha, "source": s.source, "description": s.description,
            **({"hidden": True} if not s.model_invocable else {})}


SKILL_TOOL = ToolSpec(
    name="skill",
    description=(
        "Load a skill listed in the system prompt (returns its instructions), or "
        "open one of its files: a reference file is returned as text, a file under "
        "scripts/ is run in the workspace and its output returned."),
    parameters={"type": "object", "properties": {
        "name": {"type": "string",
                 "description": 'The skill\'s name, e.g. "release-notes".'},
        "file": {"type": "string",
                 "description": 'Optional: a path inside the skill, e.g. '
                                '"reference/x.md" or "scripts/y.py".'}},
        "required": ["name"]})


class SkillRunner:
    """Serves Levels 2-4. Every other call passes to the runner below."""

    def __init__(self, inner, skills: list[Skill], sandbox: Sandbox, trace,
                 gone: dict | None = None):
        self.inner, self.sandbox, self.trace = inner, sandbox, trace
        self.by_name = {s.name: s for s in skills}
        self.gone = dict(gone or {})         # M19 (resume): name -> why it is not served

    async def __call__(self, call, cwd):
        if call.name != "skill":
            return await self.inner(call, cwd)
        args = call.args or {}
        s = self.by_name.get(str(args.get("name", "")))
        if s is None:
            why = self.gone.get(str(args.get("name", "")))
            if why:
                return ToolResult(output=f"Error: the skill {args.get('name')!r} is not "
                                         f"available: {why}.", ok=False, error_kind="not_found")
            return ToolResult(output=f"Error: no skill named {args.get('name')!r}. "
                                     f"Skills: {', '.join(n for n, x in self.by_name.items() if x.model_invocable) or 'none'}.",
                              ok=False, error_kind="not_found")
        rel = args.get("file")
        if not rel and not s.model_invocable:                          # M19
            return ToolResult(output=f"Error: the skill {s.name!r} is invoked by the person, "
                                     f"as /{s.name}; it is not loaded with the skill tool.",
                              ok=False, error_kind="denied")
        if not rel:                                                    # Level 2
            return self._text(s, 2, None, s.body)
        # Resolve FIRST, then contain: `../../.env` and a symlink that points
        # out of the skill both land outside s.root (M3's order).
        path = (s.root / str(rel)).resolve()
        if not path.is_relative_to(s.root) or not path.is_file():
            return ToolResult(output=f"Error: {s.name} has no file {rel!r}.",
                              ok=False, error_kind="not_found")
        if path.parent.name != "scripts":                             # Level 3
            return self._text(s, 3, rel, path.read_text(encoding="utf-8",
                                                        errors="replace"))
        return await self._run(s, rel, path)                          # Level 4

    def _text(self, s: Skill, level: int, rel, text: str) -> ToolResult:
        self.trace.emit("skill_loaded", name=s.name, level=level, file=rel,
                        sha=s.sha, chars=len(text))
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT] + f"\n[truncated at {MAX_TEXT} characters]"
        return ToolResult(output=text)

    async def _run(self, s: Skill, rel: str, path: Path) -> ToolResult:
        interp = RUNNERS.get(path.suffix)
        if interp is None:
            return ToolResult(output=f"Error: {rel!r} is not a script this harness "
                                     f"runs (.py or .sh).", ok=False, error_kind="denied")
        if self.sandbox.backend != "docker":
            where = str(path)
        elif s.source == "project":          # M19: inside the workspace already
            where = path.relative_to(Path(self.sandbox.workspace).resolve()).as_posix()
        else:
            where = (f"{USER_MOUNT if s.source == 'user' else MOUNT}/"
                     f"{path.relative_to(s.root.parent).as_posix()}")
        # The model passes NO arguments: a script is operator code with a
        # hook's trust, and free text on its command line would make every
        # skill script a bash tool that skips the policy gate.
        done = await self.sandbox.run(f"{interp} {shlex.quote(where)} .")
        out = done.output.replace(str(s.root.parent), "<skills>")
        out = out.replace(where, f"<skill:{s.name}>/{rel}")
        self.trace.emit("skill_loaded", name=s.name, level=4, file=rel, sha=s.sha,
                        exit_code=done.exit_code, chars=len(out))
        # Convention: 0 = clean, 1 = findings (failing tests), else broken.
        ok = done.exit_code in (0, 1) and not done.killed
        return ToolResult(output=_truncate(out) + f"\n[exit {done.exit_code}]", ok=ok,
                          error_kind=None if ok else "script_failed",
                          exit_code=done.exit_code)


SYSTEM_NOTE = "You also have the skill tool."


def extension(skills: list[Skill], *, workspace: Path | None = None, trace=None,
              backend: str = "host", skills_root: Path | None = None,
              protect: tuple[str, ...] = (), shadowed: list | None = None,
              entries: list | None = None, gone: dict | None = None) -> Extension:
    """The skills extension for one session. `workspace` and `trace` are only
    needed to RUN it; replay rebuilds the prefix without them (wrap=None).
    M19: only the operator's skills are listed in the system prompt (E5);
    `entries` lets replay record exactly what it was given."""
    wrap = None
    if workspace is not None:
        ws = Path(workspace).resolve()
        outside = [s for s in skills if not s.root.is_relative_to(ws)]
        roots = sorted({s.root.parent for s in outside})
        mounts = tuple((s.root.parent, USER_MOUNT if s.source == "user" else MOUNT)
                       for s in {x.source: x for x in outside}.values())   # one per root
        box = Sandbox(workspace, backend=backend, read_extra=tuple(roots),
                      ro_mounts=mounts, protect=protect)   # M9: a script runs the tests
        wrap = lambda inner: SkillRunner(inner, skills, box, trace, gone)   # noqa: E731
    operator = [s for s in skills if s.source == "operator"]
    cfg = {"skills": entries if entries is not None else [entry(s) for s in skills]}
    if shadowed:
        cfg["shadowed"] = [{k: v for k, v in x.items() if k != "sha"} for x in shadowed]
    return Extension(
        name="skills", specs=(SKILL_TOOL,),
        system=listing(operator) + "\n" + SYSTEM_NOTE,
        wrap=wrap, config=cfg)
