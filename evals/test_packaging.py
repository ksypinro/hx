"""M22 -- hx as a stranger installs it (spec CLI-6; walkthrough M22 section 08; rule D8).

Until M22 hx only ever ran from its checkout, where every file is where the
author left it, so packaging mistakes were invisible: core.mcp was not in the
package list and every installed hx died on import. This test builds the
install from pyproject.toml's DECLARATIONS -- not from the tree -- into an empty
folder, and runs it from another empty folder with a fresh HX_HOME and no
checkout anywhere on the path.

The simulation follows setuptools' rules for an explicit package list: each
package's *.py files from its directory (package-dir maps hx_skills to skills/),
each package-data pattern globbed recursively under it, the py-modules, and the
metadata with the version. Its weakness is that it implements those rules
itself; so whenever setuptools is importable, the real wheel is built and its
file list must equal the simulation's (the free suite never downloads it).

Book: 1.8 (the record names the code that made it).
"""
from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

try:
    import tomllib
except ModuleNotFoundError:                             # Python 3.10: hx itself never needs it
    tomllib = None


def project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def _src(pkg: str, pdir: dict) -> Path:
    if pkg in pdir:
        return ROOT / pdir[pkg]
    head, _, rest = pkg.partition(".")
    base = ROOT / pdir[head] if head in pdir else ROOT / head
    return base.joinpath(*rest.split(".")) if rest else base


def declared_files() -> dict[str, Path]:
    """What a wheel built from pyproject.toml holds: install path -> source file."""
    cfg = project()["tool"]["setuptools"]
    pdir = cfg.get("package-dir", {})
    data = cfg.get("package-data", {})
    out: dict[str, Path] = {}
    for mod in cfg.get("py-modules", []):
        out[f"{mod}.py"] = ROOT / f"{mod}.py"
    for pkg in cfg["packages"]:
        src = _src(pkg, pdir)
        dest = pkg.replace(".", "/")
        for f in sorted(src.glob("*.py")):
            out[f"{dest}/{f.name}"] = f
        for pat in data.get(pkg, []):
            for hit in glob.glob(str(src / pat), recursive=True):
                h = Path(hit)
                if h.is_file() and "__pycache__" not in h.parts and h.suffix != ".pyc":
                    out[f"{dest}/{h.relative_to(src).as_posix()}"] = h
    return out


def install(into: Path, sha: str = "abc1234") -> Path:
    """The simulated wheel, unpacked: what pip would leave in site-packages."""
    for rel, src in declared_files().items():
        (into / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, into / rel)
    (into / "core" / "_build.json").write_text(json.dumps({"sha": sha, "tag": "m22"}))
    ver = project()["project"]["version"]
    meta = into / f"hx_agent-{ver}.dist-info"
    meta.mkdir()
    (meta / "METADATA").write_text(f"Metadata-Version: 2.1\nName: hx-agent\nVersion: {ver}\n")
    return into


class Installed:
    """An install in a temp site dir, run from an empty folder with its own home."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hx-pkg-"))
        self.site = install(self.tmp / "site")
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.cwd = self.tmp / "elsewhere"
        self.cwd.mkdir()

    def run(self, *args: str, timeout: float = 60, cwd: Path | None = None):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.home),
               "HX_HOME": str(self.home / ".hx"), "PYTHONPATH": str(self.site),
               "PYTHONDONTWRITEBYTECODE": "1", "NO_COLOR": "1"}
        code = "import sys, hx; sys.argv = ['hx', *sys.argv[1:]]; hx.entry()"
        # -P: the current folder is not put on sys.path; -s: no user site.
        return subprocess.run([PY, "-P", "-s", "-c", code, *args], cwd=cwd or self.cwd, env=env,
                              capture_output=True, text=True, timeout=timeout)

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# ---------- the declarations --------------------------------------------------------

def test_every_python_directory_is_a_declared_package():
    """core.mcp's bug, as a property: the package list equals the directories
    that hold an __init__.py (fixtures and the checkout's data excepted)."""
    declared = set(project()["tool"]["setuptools"]["packages"]) - {"hx_skills"}
    found = set()
    for top in ("core", "ext", "workflows", "evolve", "evals"):
        for init in (ROOT / top).rglob("__init__.py"):
            rel = init.parent.relative_to(ROOT)
            if "fixtures" in rel.parts or "__pycache__" in rel.parts:
                continue
            found.add(".".join(rel.parts))
    assert found == declared, f"undeclared: {sorted(found - declared)}; stale: {sorted(declared - found)}"
    # and nothing that holds Python code is silently a namespace package
    for top in ("core", "ext", "workflows"):
        for d in (ROOT / top).rglob("*"):
            if d.is_dir() and "__pycache__" not in d.parts and any(d.glob("*.py")):
                assert (d / "__init__.py").exists(), f"{d.relative_to(ROOT)} has Python but no __init__.py"


SOURCE_RELATIVE = re.compile(r"Path\(__file__\)[^\n]*")


def test_every_source_relative_read_is_declared():
    """Every module that finds a file next to its own source must find it in
    the install too. The checkout-only ones are listed, each with its reason."""
    checkout_only = {
        "hx.py": "traces/ and evals/fixtures/: the author's commands (hx eval, replay <fixture>)",
        "evolve/loop.py": "the evolution loop commits to the checkout",
        "evolve/validate.py": "the evolution loop", "evolve/evidence.py": "the evolution loop",
        "evolve/guard.py": "the evolution loop's log", "evolve/predict.py": "the evolution loop",
        "workflows/validate_plan.py": "sys.path for a hook run by the harness",
        "workflows/init.py": "places= names the workflows package itself",
        "ext/hooks.py": "names the harness's own code directories",
        "core/buildinfo.py": "decides checkout or install", "core/config.py": "the checkout's .env, only in a checkout",
        "core/trace.py": "git, only in a checkout",
    }
    files = declared_files()
    for rel, src in files.items():
        if not rel.endswith(".py") or rel in checkout_only or rel.startswith("evals/"):
            continue
        text = src.read_text(errors="replace")
        for m in SOURCE_RELATIVE.finditer(text):
            line = m.group(0)
            for name in re.findall(r'"([A-Za-z_][\w.\-]*)"', line):
                if name in ("__file__",):
                    continue
                base = (ROOT / rel).parent
                hits = [p for p in (base / name, base.parent / name) if p.exists()]
                for h in hits:
                    inst = h.relative_to(ROOT).as_posix()
                    if inst == "skills":
                        continue                         # installed as hx_skills (operator_dir)
                    ok = inst in files or any(k.startswith(inst + "/") for k in files)
                    assert ok, f"{rel} reads {inst!r} relative to its source, and it is not packaged"


def test_the_data_a_session_needs_is_declared():
    files = declared_files()
    for need in ("core/models.json", "core/schemas/settings.1.json", "core/mcp/__init__.py",
                 "evals/schemas/hx.result.1.json", "evals/schemas/hx.stream.1.json",
                 "hx_skills/python-tests/SKILL.md"):
        assert need in files, need
    comps = [k for k in files if k.startswith("evolve/components/")]
    assert len(comps) == len([p for p in (ROOT / "evolve" / "components").rglob("*")
                              if p.is_file() and "__pycache__" not in p.parts]), "components incomplete"
    assert not any(k.startswith(("gym/", "traces/", "evals/fixtures/")) for k in files)
    assert ".env" not in files and not any(k.endswith("/.env") for k in files)


# ---------- the install, run away from the checkout ----------------------------------

def test_the_install_runs_away_from_the_checkout():
    inst = Installed()
    try:
        v = inst.run("--version")
        ver = project()["project"]["version"]
        assert v.returncode == 0, v.stderr[-800:]
        assert v.stdout.strip() == f"hx {ver} (abc1234)", v.stdout     # build info, not "unknown"
        for args in (["mcp", "list"], ["sessions"], ["permissions"]):
            r = inst.run(*args)
            assert r.returncode == 0, (args, r.stderr[-800:])
        # an installed hx never reads a .env from its own package directory
        (inst.site / ".env").write_text("HX_MODEL=from-the-package\n")
        r = inst.run("-p", "hi", "--provider", "script", "--model", "nope.json",
                     "--output-format", "json")
        assert "from-the-package" not in r.stdout + r.stderr
        # a scripted session that loads an operator skill, from the installed hx_skills
        ws = inst.tmp / "ws"
        ws.mkdir()
        script = inst.tmp / "s.json"
        script.write_text(json.dumps({"turns": [
            {"calls": [{"name": "skill", "args": {"name": "python-tests"}}]},
            {"text": "Loaded."}]}))
        r = inst.run("-p", "load the skill", "--provider", "script", "--model", str(script),
                     "--output-format", "json", cwd=ws)
        assert r.returncode == 0, r.stderr[-1500:]
        res = json.loads(r.stdout.strip().splitlines()[-1])
        assert res["result"] == "Loaded.", res
        assert res.get("is_error") is False, res
        # the checkout-only commands say so, instead of a traceback
        e = inst.run("eval")
        assert e.returncode == 2 and "checkout" in e.stderr, (e.returncode, e.stderr[-400:])
    finally:
        inst.close()


def test_an_install_reads_its_key_from_the_hx_home():
    inst = Installed()
    try:
        r = inst.run("-p", "hi", "--provider", "openrouter")
        assert r.returncode != 0
        home_env = inst.home / ".hx" / ".env"
        assert str(home_env) in r.stderr and "chmod 600" in r.stderr, r.stderr
        assert "site" not in r.stderr.split("looked in")[-1], r.stderr    # never site-packages
    finally:
        inst.close()


def test_an_install_replays_a_session_older_than_its_components():
    """An outside review: an installed hx raised FileNotFoundError replaying
    the G1 fixture -- evolve/seed.json and evolve/archive/ were not packaged,
    and replay rebuilds an older session's prompt and tool words from them.
    G1 predates M10's components (the seed); the coder shift ran archived
    ones. Both must replay identical through the installed `hx`."""
    inst = Installed()
    try:
        for name in ("g1_session.jsonl", "1795851041-949f77.jsonl"):
            r = inst.run("replay", str(ROOT / "evals" / "fixtures" / name), timeout=120)
            assert r.returncode == 0 and "identical" in r.stdout, (name, r.stdout[-400:],
                                                                    r.stderr[-800:])
    finally:
        inst.close()


def test_the_real_wheel_matches_the_simulation():
    if importlib.util.find_spec("setuptools") is None:
        print("    (setuptools not installed: real wheel skipped, simulation only)")
        return
    out = Path(tempfile.mkdtemp(prefix="hx-wheel-"))
    try:
        r = subprocess.run([PY, "-m", "pip", "wheel", ".", "--no-deps", "--no-build-isolation",
                            "-w", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stderr[-1500:]
        whl = next(out.glob("*.whl"))
        real = {n for n in zipfile.ZipFile(whl).namelist()
                if ".dist-info/" not in n and "__pycache__" not in n and not n.endswith(".pyc")}
        sim = set(declared_files())
        assert real == sim, f"only in the wheel: {sorted(real - sim)[:10]}; only simulated: {sorted(sim - real)[:10]}"
    finally:
        shutil.rmtree(out, ignore_errors=True)
        shutil.rmtree(ROOT / "build", ignore_errors=True)


def test_the_fresh_machine_script_dry_run():
    """M22 (section 19): the script is the person's to run -- it downloads. Its
    dry run prints every step, runs none, and never prints the key."""
    import subprocess as sp
    env = {**os.environ, "OPENROUTER_API_KEY": "sk-or-must-not-appear"}
    for extra in ([], ["--suite"]):
        r = sp.run(["bash", str(ROOT / "evals" / "fresh_machine.sh"), "--dry-run", *extra],
                   capture_output=True, text=True, env=env, timeout=60)
        assert r.returncode == 0, r.stderr
        assert "sk-or-must-not-appear" not in r.stdout + r.stderr
        lines = r.stdout.splitlines()
        assert lines and all(ln.startswith("+ ") for ln in lines), r.stdout
    assert any("hx -p" in ln for ln in sp.run(
        ["bash", str(ROOT / "evals" / "fresh_machine.sh"), "--dry-run"],
        capture_output=True, text=True, timeout=60).stdout.splitlines())


if __name__ == "__main__":
    import time
    t0 = time.monotonic()
    if tomllib is None:
        print("packaging: SKIP (needs Python 3.11+ to read pyproject.toml)")
        raise SystemExit(0)
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"packaging: PASS  ({time.monotonic() - t0:.1f}s)")
