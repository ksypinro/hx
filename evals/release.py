"""M22 -- build the wheel, with build info (spec CLI-6; Book 1.8, a record names its code).

    python evals/release.py          # dist/hx_agent-<version>-py3-none-any.whl

The only way a wheel should be built. It writes core/_build.json -- the sha and
tag of the commit being packed -- into the package for the duration of the
build, so an installed hx can say which code it is (core/buildinfo.py) and its
traces record a real `harness` instead of "unknown".

Refuses a dirty tree: a wheel whose sha does not describe its contents is M4's
"-dirty" trace problem again, shipped to other people. Needs setuptools>=64 in
this Python (pip wheel --no-build-isolation: no download happens here; if
setuptools is missing it says so and stops).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "core" / "_build.json"


def git(*a: str) -> str:
    return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


def build_info() -> dict:
    return {"sha": git("rev-parse", "--short", "HEAD"),
            "tag": git("describe", "--tags", "--always")}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if git("status", "--porcelain", "--", ".", ":(exclude)evals/snapshots", ":(exclude)traces"):
        print("release: the tree is dirty; commit first", file=sys.stderr)
        return 2
    if importlib.util.find_spec("setuptools") is None:
        print("release: setuptools is not installed in this Python; install it "
              "(pip install 'setuptools>=64' -- a download) and run again", file=sys.stderr)
        return 2
    info = build_info()
    BUILD.write_text(json.dumps(info) + "\n")
    try:
        code = subprocess.call([sys.executable, "-m", "pip", "wheel", ".", "--no-deps",
                                "--no-build-isolation", "-w", "dist", *argv], cwd=ROOT)
    finally:
        BUILD.unlink(missing_ok=True)
    if code == 0:
        print(f"release: built {info['tag']} ({info['sha']}) into dist/")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
