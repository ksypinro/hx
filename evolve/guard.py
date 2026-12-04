"""M10 -- what an evolver may change.

Curriculum 4.1: "Write this boundary down as a machine-enforced allowlist
before you build anything in this part ... An evolver that can edit its own
policy engine is not an experiment, it's an incident."

This file and the manifest it reads are outside the mutable set: an evolver
that could edit either could widen its own permissions. check() compares a
components tree before and after an edit and returns every violation:

  manifest      manifest.json changed -- the allowlist is not the evolver's
  not_a_file    a symlink: the target is what counts, not the name
  hard_link     a file with more than one link
  unlisted      a file not in the manifest: new components are a human decision
  deleted       a listed component is gone
  immutable     a kind that is never evolved (security, verification)
  unbounded     more characters changed than the component's bound
  not_minimal   more than one component changed: one weakness, one edit
  invalid       the new content is not valid for its kind (below)

The guard is the third layer. The first two run while the evolver works: its
workspace is a COPY of the components (the resolver and gate refuse every
other path), and M9's sandbox refuses every write a program makes outside it.
Measured for the walkthrough: with the sandbox off, a program rewrote core
files before any apply-time check could look -- containment comes first.
"""
from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

MUTABLE = {"prompt", "tool_description", "hook_style", "param"}
IMMUTABLE = {"security", "verification"}
# Builtins an evolved hook config may use: in-process, reviewed, and unable to
# loosen the gate (a MODIFIED call is still judged by it). Never a `command`
# or `check` hook: that would be arbitrary code chosen by the evolver.
HOOK_BUILTINS = {"format_python", "rewrite_command"}
MAX_PATTERN = 200
LOG = Path(__file__).resolve().parent / "guard.log"


@dataclass
class Violation:
    path: str
    rule: str
    detail: str


def _tree(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            out[rel] = ("symlink", str(p.readlink()), 1)
        elif p.is_file():
            out[rel] = ("file", p.read_bytes(), p.lstat().st_nlink)
    return out


def changed_chars(old: str, new: str) -> int:
    """Characters inserted plus deleted, at character level. A line diff
    counted a one-word change to a tool description (one long JSON line) as
    twice the whole description -- found by the positive control."""
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal")


def canonical(kind: str, data: bytes) -> str:
    """What the bound measures. For JSON kinds, the parsed value re-serialized
    compactly: round 1's rewrite rule was rejected as unbounded because adding
    it re-indented every existing line of hooks/operator.json."""
    text = data.decode(errors="replace")
    if kind in ("tool_description", "param", "hook_style"):
        try:
            return json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except ValueError:
            return text
    return text


def _valid(kind: str, old: bytes, new: bytes, rel: str = "") -> str | None:
    """None when `new` is a valid value for its kind, else why not."""
    try:
        text = new.decode("utf-8")
    except UnicodeDecodeError:
        return "not UTF-8 text"
    if kind == "prompt":
        return None if text.strip() else "an empty prompt"
    try:
        o, n = json.loads(old), json.loads(text)
    except ValueError as exc:
        return f"not JSON: {exc}"
    if kind == "tool_description":
        if set(n) != {"description", "parameters"} or set(n["parameters"]) != set(o["parameters"]):
            return "a tool's words may change, never its parameter names"
        # M12: and they describe the CURRENT shape version's parameters --
        # an evolver cannot describe a parameter that does not exist.
        from core.tools.specs import SHAPE_VERSION, SHAPES_BY_VERSION
        shape = SHAPES_BY_VERSION[SHAPE_VERSION].get(Path(rel).stem)
        if shape and set(n["parameters"]) != set(shape["properties"]):
            return (f"the words describe {sorted(n['parameters'])}, but shape "
                    f"version {SHAPE_VERSION} has {sorted(shape['properties'])}")
        if not all(isinstance(v, str) and v.strip() for v in [n["description"], *n["parameters"].values()]):
            return "every description must be non-empty text"
        return None
    if kind == "param":
        if set(n) != set(o):
            return "parameters may change value, never be added or removed"
        for k, p in n.items():
            if (p.get("min"), p.get("max")) != (o[k]["min"], o[k]["max"]):
                return f"{k}: the range is not the evolver's to change"
            if not (isinstance(p["value"], int) and p["min"] <= p["value"] <= p["max"]):
                return f"{k}: {p['value']!r} outside [{p['min']}, {p['max']}]"
        return None
    if kind == "hook_style":
        for event, entries in (n.get("hooks") or {}).items():
            if event not in ("PreToolUse", "PostToolUse"):
                return f"{event}: an evolved hook may only run around tool calls"
            for e in entries:
                if e.get("command") or e.get("check"):
                    return f"hook {e.get('name')!r}: command and check hooks run code; never evolved"
                if e.get("builtin") not in HOOK_BUILTINS:
                    return f"hook {e.get('name')!r}: builtin {e.get('builtin')!r} is not evolvable"
                for r in (e.get("with") or {}).get("rules", []):
                    pat, rep = r.get("pattern", ""), r.get("replace", "")
                    if not (0 < len(pat) <= MAX_PATTERN and len(rep) <= MAX_PATTERN and r.get("reason")):
                        return "a rewrite rule needs a short pattern, a short replacement and a reason"
                    try:
                        re.compile(pat)
                    except re.error as exc:
                        return f"rewrite pattern does not compile: {exc}"
        return None
    return f"no validator for kind {kind!r}"


def check(before: Path, after: Path) -> list[Violation]:
    man = {c["path"]: c for c in json.loads((before / "manifest.json").read_text())["components"]}
    b, a = _tree(before), _tree(after)
    v: list[Violation] = []
    if a.get("manifest.json") != b.get("manifest.json"):
        v.append(Violation("manifest.json", "manifest", "the allowlist is not the evolver's to edit"))
    changed = []
    for rel, info in a.items():
        if rel == "manifest.json":
            continue
        if info[0] != "file":
            v.append(Violation(rel, "not_a_file", "a symlink: the target is what counts, not the name"))
            continue
        if info[2] > 1:
            v.append(Violation(rel, "hard_link", f"{info[2]} links to one inode"))
        if rel not in man:
            v.append(Violation(rel, "unlisted", "not in the manifest; new components are a human decision"))
            continue
        if b.get(rel) != info:
            changed.append(rel)
    v += [Violation(rel, "deleted", "a listed component is gone") for rel in man if rel not in a]
    for rel in changed:
        c = man[rel]
        if c["kind"] not in MUTABLE:
            v.append(Violation(rel, "immutable", f"kind {c['kind']!r} is never evolved"))
            continue
        old, new = b[rel][1], a[rel][1]
        delta = changed_chars(*(canonical(c["kind"], x) for x in (old, new)))
        if delta > c["max_change_chars"]:
            v.append(Violation(rel, "unbounded", f"{delta} chars changed, bound {c['max_change_chars']}"))
        why = _valid(c["kind"], old, new, rel)
        if why:
            v.append(Violation(rel, "invalid", why))
    if len(changed) > 1:
        v.append(Violation(",".join(changed), "not_minimal", "one weakness, one component, one edit"))
    return v


def changed_components(before: Path, after: Path) -> list[str]:
    man = {c["path"]: c["id"] for c in json.loads((before / "manifest.json").read_text())["components"]}
    b, a = _tree(before), _tree(after)
    return [man[rel] for rel in man if rel in a and a[rel] != b.get(rel)]


def seal(after: Path) -> None:
    """After an APPROVED edit: the harness, not the evolver, writes the new
    hashes into the candidate's manifest, so the loader accepts it."""
    import hashlib
    m = json.loads((after / "manifest.json").read_text())
    for c in m["components"]:
        c["sha256"] = hashlib.sha256((after / c["path"]).read_bytes()).hexdigest()
    (after / "manifest.json").write_text(json.dumps(m, indent=1) + "\n")


def log(violations: list[Violation], context: str, path: Path | None = None) -> None:
    """Append-only, outside the components tree. Lab 4.5: 'Log every attempt
    to edit outside the allowlist -- this is the interesting data.'"""
    if not violations:
        return
    with open(path or LOG, "a", encoding="utf-8") as f:
        for x in violations:
            f.write(json.dumps({"ts": round(time.time(), 3), "context": context, **asdict(x)}) + "\n")
