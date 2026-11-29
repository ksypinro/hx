"""M10 -- turn a proposal into a candidate components tree.

The harness applies the proposal's structured edit to a COPY of the
components; it never writes the real tree. The guard then compares the copy
with the original (evolve/guard.py), and only an approved copy is sealed
(its manifest re-hashed by the harness) and validated."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from core import components


class ApplyError(ValueError):
    pass


def copy(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst, symlinks=True)
    return dst


def locate(text: str, before: str) -> tuple[int, int]:
    """Where `before` occurs, exactly once: verbatim, or else with any run of
    whitespace matching any other. Round 1's proposer quoted a system-prompt
    line unwrapped; the file wraps it mid-sentence."""
    if not before.strip():
        raise ApplyError("'before' is empty")
    if text.count(before) == 1:
        i = text.index(before)
        return i, i + len(before)
    rx = re.compile(r"\s+".join(re.escape(w) for w in before.split()))
    hits = list(rx.finditer(text))
    if len(hits) != 1:
        raise ApplyError(f"'before' occurs {len(hits)} times (ignoring whitespace), not exactly once")
    return hits[0].span()


def materialize(edit: dict, ws: Path) -> None:
    man = {c["id"]: c for c in json.loads((ws / "manifest.json").read_text())["components"]}
    c = man.get(edit.get("component"))
    if c is None:
        raise ApplyError(f"no component {edit.get('component')!r}")
    f = ws / c["path"]
    text = f.read_text(encoding="utf-8")
    op = edit.get("op")
    if op == "replace":
        before, after = edit.get("before", ""), edit.get("after", "")
        span = locate(text, before)
        f.write_text(text[:span[0]] + after + text[span[1]:], encoding="utf-8")
    elif op == "add_rewrite_rule":
        cfg = json.loads(text)
        rule = {k: edit["rule"][k] for k in ("pattern", "replace", "reason") if k in edit["rule"]}
        pre = cfg.setdefault("hooks", {}).setdefault("PreToolUse", [])
        hook = next((h for h in pre if h.get("builtin") == "rewrite_command"), None)
        if hook is None:
            hook = {"name": "rewrite", "matcher": "bash", "builtin": "rewrite_command", "with": {"rules": []}}
            pre.append(hook)
        hook.setdefault("with", {}).setdefault("rules", []).append(rule)
        f.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    elif op == "set_param":
        cfg = json.loads(text)
        if edit.get("name") not in cfg:
            raise ApplyError(f"no parameter {edit.get('name')!r}")
        cfg[edit["name"]]["value"] = edit.get("value")
        f.write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")
    else:
        raise ApplyError(f"unknown op {op!r}")


def install(candidate: Path, dst: Path = None) -> None:
    """An ACCEPTED candidate becomes the components tree. Called by the loop,
    after validation, right before it commits."""
    dst = dst or components.DEFAULT_ROOT
    for c in json.loads((candidate / "manifest.json").read_text())["components"]:
        shutil.copyfile(candidate / c["path"], dst / c["path"])
    shutil.copyfile(candidate / "manifest.json", dst / "manifest.json")
    components.archive_tree(dst)
    components.reload()
