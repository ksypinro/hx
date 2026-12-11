"""M22 -- what this copy of hx is: a checkout, or an install (spec CLI-6, rule D8).

Until M22 hx was only ever run from its own checkout (`pipx install --editable .`),
so every file was where the author left it and every packaging mistake was
invisible. An installed hx has no .git, no .env and no gym/. This module is the
one place that knows which of the two it is running as, and what each can tell
about itself:

  checkout  -- pyproject.toml beside the code: git is the truth for the sha, and
               pyproject.toml for the version
  install   -- core/_build.json, written into the wheel by evals/release.py, for
               the sha; the installed metadata for the version

Book: 1.8 (a record names the code that made it).
"""
from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = Path(__file__).resolve().parent / "_build.json"
DIST = "hx-agent"


def is_checkout() -> bool:
    """A checkout has its pyproject.toml beside the packages; a wheel never ships one."""
    return (ROOT / "pyproject.toml").is_file() and (ROOT / "core").is_dir()


@cache
def build_info() -> dict | None:
    """What evals/release.py recorded when it built the wheel: {sha, tag}. None
    in a checkout (the file is gitignored and deleted after a build)."""
    try:
        info = json.loads(BUILD.read_text())
        return info if isinstance(info, dict) and info.get("sha") else None
    except (OSError, ValueError):
        return None


def version() -> str:
    """The version, written in exactly one place: pyproject.toml. A checkout
    reads it there (an editable install's metadata goes stale at the next bump);
    an install reads the metadata the wheel was built with."""
    if is_checkout():
        m = re.search(r'(?m)^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text())
        if m:
            return m.group(1)
    try:
        from importlib.metadata import version as pkg_version
        return pkg_version(DIST)
    except Exception:                                   # noqa: BLE001 -- a bare copy says so
        return "unknown"


def operator_dir(name: str) -> Path:
    """A top-level data directory of the checkout (skills/), or the package it
    is installed as (hx_skills/, pyproject.toml's package-dir)."""
    here = ROOT / name
    if is_checkout() and here.is_dir():
        return here
    return ROOT / f"hx_{name}"
