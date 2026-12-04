"""M10 -- the harness's editable components, loaded from files.

Curriculum 4.1: "every editable component gets a file-level representation,
making the action space explicit and revertible." The M10 audit found 11
prompt texts and 28 parameters living as Python constants; the ones evolution
may touch now live in evolve/components/, listed in manifest.json with a
kind, a change bound and a sha256.

A component is checked against the manifest when it is read. A mismatch
refuses to start: a component that changed without a manifest update changed
without the guard (evolve/guard.py), and the guard is the only way in. The
manifest itself is updated only by the harness, after the guard approves.

Every version ever run is kept in evolve/archive/<sha256>, and session_start
records the versions a session ran with, so replay can rebuild the exact
prefix of a session recorded before an accepted edit (core/replay.py).

HX_COMPONENTS points the loader at another tree: a candidate's, during
validation (evolve/validate.py).
"""
from __future__ import annotations

import hashlib
import json
import os
from functools import cache
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEFAULT_ROOT = REPO / "evolve" / "components"
DEFAULT_ARCHIVE = REPO / "evolve" / "archive"


class ComponentTampered(RuntimeError):
    pass


def root() -> Path:
    return Path(os.getenv("HX_COMPONENTS") or DEFAULT_ROOT)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@cache
def _manifest(r: str) -> dict:
    m = json.loads((Path(r) / "manifest.json").read_text())
    return {c["id"]: c for c in m["components"]}


def manifest() -> dict:
    return _manifest(str(root()))


@cache
def _read(r: str, cid: str) -> bytes:
    c = _manifest(r)[cid]
    data = (Path(r) / c["path"]).read_bytes()
    if sha256(data) != c["sha256"]:
        raise ComponentTampered(
            f"{c['path']} does not match evolve/components/manifest.json. Components "
            f"change only through evolve/guard.py, which updates the manifest; a hand "
            f"edit must update the manifest in a reviewed commit.")
    return data


def reload() -> None:
    """Forget what was read. Components are read once per process; a process
    that edits a tree (the guard's apply step, a test) must call this."""
    _manifest.cache_clear()
    _read.cache_clear()


def text(cid: str) -> str:
    return _read(str(root()), cid).decode("utf-8")


def json_(cid: str):
    return json.loads(text(cid))


def param(name: str):
    p = json_("params")[name]
    v = p["value"]
    if not p["min"] <= v <= p["max"]:
        raise ComponentTampered(f"params.json: {name}={v} outside [{p['min']}, {p['max']}]")
    return v


def versions() -> dict:
    """{component id: sha256}: which harness a session ran, by content."""
    return {cid: c["sha256"] for cid, c in manifest().items()}


def digest(v: dict | None = None) -> str:
    """A short name for a set of versions: an arm's identity in the traces."""
    v = versions() if v is None else v
    return sha256(json.dumps(v, sort_keys=True).encode())[:12]


def archive_dir() -> Path:
    return Path(os.getenv("HX_ARCHIVE") or DEFAULT_ARCHIVE)


def archived(sha: str) -> bytes:
    f = archive_dir() / sha
    if not f.exists():
        raise FileNotFoundError(f"component version {sha[:12]} is not in evolve/archive/")
    data = f.read_bytes()
    if sha256(data) != sha:
        raise ComponentTampered(f"evolve/archive/{sha[:12]} does not match its name")
    return data


def archive_tree(r: Path) -> None:
    """Keep every version of every component in `r`, by content hash."""
    a = archive_dir()
    a.mkdir(parents=True, exist_ok=True)
    for c in json.loads((r / "manifest.json").read_text())["components"]:
        data = (r / c["path"]).read_bytes()
        dst = a / sha256(data)
        if not dst.exists():
            dst.write_bytes(data)


SEED = REPO / "evolve" / "seed.json"


def seed_versions() -> dict:
    """The versions the constants had when they moved to files (M10). A
    session recorded before then ran exactly these."""
    return json.loads(SEED.read_text())


def archived_specs(recorded: dict | None, specs: list, shapes: int | None = None) -> list:
    """`specs` with every CORE tool's words as `recorded` had them -- for
    agent sessions (a G6 coder or initializer shift, M7's search subagent),
    which take their tool lists from agent configuration. Round 1 of the live
    loop found it: a candidate's grep description made those fixtures
    diverge on prefix, and the replay gate refused the candidate."""
    v = recorded or seed_versions()
    from .tools.specs import ORDER, SHAPE_VERSION, build
    shapes = shapes or 1
    if shapes == SHAPE_VERSION and not any(
            v.get(f"tool.{n}") and v[f"tool.{n}"] != versions().get(f"tool.{n}") for n in ORDER):
        return specs
    words = ((lambda name: json.loads(archived(v[f"tool.{name}"])))
             if any(f"tool.{n}" in v for n in ORDER) else None)
    old = {s.name: s for s in build(words, shapes=shapes)}
    return [old.get(s.name, s) for s in specs]


def replay_config(recorded: dict | None, shapes: int | None = None) -> dict:
    """run_session keyword arguments that rebuild a recorded session's prefix:
    the system prompt and the tool words it ran with, from the archive, on the
    tool SHAPE version it ran with (M12; None = 1, the only version before
    M12). Empty when all of them equal today's, so the common path is
    unchanged."""
    from .tools.specs import SHAPE_VERSION, build
    v = recorded or seed_versions()
    now = versions()
    shapes = shapes or 1
    kw = {}
    if v.get("system") and v["system"] != now.get("system"):
        kw["system"] = archived(v["system"]).decode("utf-8")
    tool_ids = [k for k in v if k.startswith("tool.")]
    words_differ = any(v[k] != now.get(k) for k in tool_ids)
    if words_differ or shapes != SHAPE_VERSION:
        words = (lambda name: json.loads(archived(v[f"tool.{name}"]))) if tool_ids else None
        kw["specs"] = build(words, shapes=shapes)
    if shapes != SHAPE_VERSION:
        kw["tool_shapes"] = shapes
    return kw
