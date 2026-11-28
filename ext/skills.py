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

Skills come from the operator's directory only. A skill is prompt text the
model reads AS INSTRUCTIONS, and its scripts are code; one inside the
workspace would be both, installed by cloning a repository (section 19).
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
# The operator's skills: the only place skills are loaded from.
OPERATOR_DIR = Path(__file__).resolve().parent.parent / "skills"


class SkillError(ValueError):
    """A skill that cannot be loaded. Raised at startup, never skipped."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    root: Path            # the folder; never shown to the model or the trace
    body: str
    sha: str              # every file in the folder, so replay can tell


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
    meta = {}
    for line in m.group(1).splitlines():
        key, sep, value = line.partition(":")       # first colon only: the
        if sep:                                      # description contains more
            meta[key.strip()] = value.strip()
    name, desc = meta.get("name", ""), meta.get("description", "")
    if not NAME.fullmatch(name) or len(name) > MAX_NAME or name != root.name:
        raise SkillError(f"{root.name}: name must be [a-z0-9-], <= {MAX_NAME} chars, "
                         f"and equal the folder name (got {name!r})")
    if not desc or len(desc) > MAX_DESC:
        raise SkillError(f"{name}: description must be 1-{MAX_DESC} characters")
    body = text[m.end():].strip()
    if len(body.splitlines()) > MAX_BODY_LINES:
        raise SkillError(f"{name}: body is over {MAX_BODY_LINES} lines; move detail "
                         f"into reference files the body points to")
    return Skill(name, desc, root.resolve(), body, folder_sha(root))


def discover(roots) -> list[Skill]:
    found: dict[str, Skill] = {}
    for base in roots:
        for md in sorted(Path(base).glob("*/SKILL.md")):
            s = parse(md.parent)
            if s.name in found:
                raise SkillError(f"two skills are named {s.name!r}")
            found[s.name] = s
    return [found[k] for k in sorted(found)]          # sorted: a stable prefix


LISTING_HEAD = (
    "Skills: task-specific instructions, shown here only by name and "
    "description. Before your FIRST other tool call, load every skill whose "
    "description matches the task (skill tool); if none matches, do not load one.")


def listing(skills: list[Skill]) -> str:
    return LISTING_HEAD + "\n" + "\n".join(f"- {s.name}: {s.description}" for s in skills)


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

    def __init__(self, inner, skills: list[Skill], sandbox: Sandbox, trace):
        self.inner, self.sandbox, self.trace = inner, sandbox, trace
        self.by_name = {s.name: s for s in skills}

    async def __call__(self, call, cwd):
        if call.name != "skill":
            return await self.inner(call, cwd)
        args = call.args or {}
        s = self.by_name.get(str(args.get("name", "")))
        if s is None:
            return ToolResult(output=f"Error: no skill named {args.get('name')!r}. "
                                     f"Skills: {', '.join(self.by_name) or 'none'}.",
                              ok=False, error_kind="not_found")
        rel = args.get("file")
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
        where = (f"{MOUNT}/{path.relative_to(s.root.parent).as_posix()}"
                 if self.sandbox.backend == "docker" else str(path))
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
              protect: tuple[str, ...] = ()) -> Extension:
    """The skills extension for one session. `workspace` and `trace` are only
    needed to RUN it; replay rebuilds the prefix without them (wrap=None)."""
    wrap = None
    if workspace is not None:
        roots = sorted({s.root.parent for s in skills})
        mounts = tuple((r, MOUNT) for r in roots[:1])     # one operator root
        box = Sandbox(workspace, backend=backend, read_extra=tuple(roots),
                      ro_mounts=mounts, protect=protect)   # M9: a script runs the tests
        wrap = lambda inner: SkillRunner(inner, skills, box, trace)   # noqa: E731
    return Extension(
        name="skills", specs=(SKILL_TOOL,),
        system=listing(skills) + "\n" + SYSTEM_NOTE,
        wrap=wrap,
        config={"skills": [{"name": s.name, "sha": s.sha} for s in skills]})
