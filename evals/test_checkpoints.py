"""M17 -- the checkpoint store (spec CKP-1, CKP-3, CKP-4, CKP-5; walkthrough
sections 07, 08, 11, 12, 16, 19).

    property     CKP-1's check: random edit sequences through the REAL edit
                 tools, then a restore to a random checkpoint, give every tracked
                 file the exact bytes and mode it had when that checkpoint opened
    mutations    the property catches the two bugs it exists for: snapshotting
                 text instead of bytes, and taking the latest snapshot instead
                 of the earliest (a test that cannot fail proves nothing)
    details      first write only; absent + created directories; fail closed;
                 restore points and undo; a damaged blob refuses the restore
    CKP-3        what changed outside hx's edit tools, by fingerprint
    CKP-4        the three-way rule: ask only when it matters
    GC           by the trace's age; shared blobs and locked sessions kept;
                 traces never touched

Real files in temp directories, no model. Free.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.checkpoints import (BlobStore, CheckpointError, Checkpoints, Entry,  # noqa: E402
                              changed, fingerprint)
from core.tools.layer import ToolLayer                                      # noqa: E402

SEEDS = int(os.environ.get("HX_CKP_SEEDS", "500"))      # about 10 s


def fresh(rnd: random.Random | None = None):
    """A workspace with the awkward files on purpose (measurement 7): CRLF
    line endings, Latin-1 bytes, an executable script."""
    td = Path(tempfile.mkdtemp(prefix="hx-ckp-"))
    ws = td / "ws"
    ws.mkdir()
    (ws / "crlf.txt").write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    (ws / "latin.txt").write_bytes(b"caf\xe9 au lait\nsecond line\n")
    (ws / "run.sh").write_bytes(b"#!/bin/sh\necho hi\n")
    os.chmod(ws / "run.sh", 0o755)
    (ws / "plain.py").write_text("x = 1\ny = 2\nz = 3\n")
    layer = ToolLayer(ws)
    cps = Checkpoints(ws, td / "cp" / "s1", BlobStore(td / "cp" / "blobs"))
    layer.before_write, layer.after_write = cps.before_write, cps.after_write
    return ws, cps, layer


def tree_state(ws: Path) -> dict:
    out = {}
    for p in sorted(ws.rglob("*")):
        if p.is_file():
            out[p.relative_to(ws).as_posix()] = (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
    return out


def dirs(ws: Path) -> set:
    return {p.relative_to(ws).as_posix() for p in ws.rglob("*") if p.is_dir()}


async def random_write(rnd: random.Random, layer: ToolLayer, ws: Path) -> None:
    existing = [p for p in sorted(ws.rglob("*")) if p.is_file()]
    op = rnd.choice(["edit", "edit", "write_existing", "create", "create_deep"])
    word = f"w{rnd.randint(0, 999)}"
    if op in ("edit", "write_existing") and existing:
        p = rnd.choice(existing)
        rel = p.relative_to(ws).as_posix()
        await layer.read_file(rel)                       # the model must read first (M2)
        if op == "edit":
            text = p.read_text(encoding="utf-8", errors="replace")
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if lines:
                old = rnd.choice(lines)
                await layer.edit_file(rel, old, f"{old} {word}", replace_all=True)
        else:
            await layer.write_file(rel, f"rewritten {word}\n")
    elif op == "create":
        await layer.write_file(f"new{rnd.randint(0, 4)}.txt", f"made {word}\n")
    else:
        await layer.write_file(f"d{rnd.randint(0, 2)}/e{rnd.randint(0, 2)}/f.txt", f"deep {word}\n")


def run_property(seeds: int, cls=Checkpoints) -> tuple[int, str] | None:
    """The CKP-1 property over `seeds` cases; the first failure, or None."""
    for seed in range(seeds):
        rnd = random.Random(seed)
        ws, cps, layer = fresh(rnd)
        if cls is not Checkpoints:
            cps.__class__ = cls
            layer.before_write, layer.after_write = cps.before_write, cps.after_write
        truth, tdirs = {}, {}
        n = rnd.randint(2, 8)

        async def session():
            for k in range(1, n + 1):
                truth[k], tdirs[k] = tree_state(ws), dirs(ws)  # the test's own ground truth
                cps.open(k, f"message {k}")
                for _ in range(rnd.randint(0, 5)):
                    await random_write(rnd, layer, ws)
        asyncio.run(session())
        k = rnd.randint(1, n)
        target = cps.get(k)
        cps.apply(cps.plan(target, fingerprint(ws)), n, overwrite=())
        tracked = {rel for m in cps.manifests if m.order >= target.order for rel in m.files}
        now = tree_state(ws)
        for rel in tracked:
            if now.get(rel) != truth[k].get(rel):
                return seed, f"#{k} {rel}: {now.get(rel)!r} != {truth[k].get(rel)!r}"
        if not dirs(ws) <= tdirs[k]:
            return seed, f"#{k}: directories left behind {sorted(dirs(ws) - tdirs[k])}"
    return None


def test_restore_is_byte_identical_for_random_edit_sequences():
    bad = run_property(SEEDS)
    assert bad is None, f"seed {bad[0]}: {bad[1]}"


class TextSnapshots(Checkpoints):
    """Mutation 1: snapshot the text the tool read, not the bytes."""
    def before_write(self, p):
        m = self.current
        rel = self.rel(p)
        if m is None or rel in m.files:
            return
        if p.exists():
            text = p.read_text(encoding="utf-8", errors="replace")
            m.files[rel] = Entry(self.blobs.put(text.encode()), p.stat().st_mode)
        else:
            m.files[rel] = Entry(None, dirs=self._missing_dirs(p.parent))
        self._save(m)


class LatestSnapshot(Checkpoints):
    """Mutation 2: the LATEST snapshot at or after the target."""
    def plan(self, target, fp_now):
        saved = self.manifests
        self.manifests = list(reversed(sorted(saved, key=lambda m: m.order)))
        try:
            want = {}
            for m in self.manifests:
                if m.order >= target.order:
                    for rel, e in m.files.items():
                        want.setdefault(rel, e)
            p = super().plan(target, fp_now)
            from core.checkpoints import Step, sha
            steps = []
            for rel, e in sorted(want.items()):
                f = self.ws / rel
                now = sha(f.read_bytes()) if f.is_file() else None
                if now != e.before:
                    steps.append(Step(rel, e.before, e.mode, list(e.dirs), now, False))
            p.steps = steps
            return p
        finally:
            self.manifests = saved


def test_the_property_catches_both_mutations():
    for mutant in (TextSnapshots, LatestSnapshot):
        assert run_property(SEEDS, mutant) is not None, f"{mutant.__name__} survived the property"


def test_first_write_only_absent_and_created_dirs():
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.read_file("plain.py")
        await layer.edit_file("plain.py", "x = 1", "x = 10")
        await layer.edit_file("plain.py", "y = 2", "y = 20")       # second write: no new snapshot
        await layer.write_file("a/b/c.txt", "new\n")
        m = cps.get(1)
        assert set(m.files) == {"plain.py", "a/b/c.txt"}
        assert m.files["a/b/c.txt"].before is None and m.files["a/b/c.txt"].dirs == ["a/b", "a"]
        assert cps.blobs.get(m.files["plain.py"].before) == b"x = 1\ny = 2\nz = 3\n"
        # a failed edit changes nothing, so it saves nothing
        cps.open(2, "two")
        r = await layer.edit_file("plain.py", "no such text", "x")
        assert not r.ok and cps.get(2).files == {}
        cps.apply(cps.plan(cps.get(1), fingerprint(ws)), 2)
        assert (ws / "plain.py").read_text() == "x = 1\ny = 2\nz = 3\n"
        assert not (ws / "a").exists()
    asyncio.run(go())


def test_a_created_dir_with_someone_elses_file_is_kept():
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.write_file("out/report.txt", "r\n")
        (ws / "out" / "mine.txt").write_text("the person's\n")     # not hx's
        cps.apply(cps.plan(cps.get(1), fingerprint(ws)), 1)
        assert not (ws / "out" / "report.txt").exists()
        assert (ws / "out" / "mine.txt").read_text() == "the person's\n"   # rmdir, never rmtree
    asyncio.run(go())


def test_fail_closed_when_the_store_cannot_write():
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.read_file("plain.py")
        blobs = cps.blobs.root
        blobs.mkdir(parents=True, exist_ok=True)
        os.chmod(blobs, 0o500)
        try:
            r = await layer.edit_file("plain.py", "x = 1", "x = 2")
        finally:
            os.chmod(blobs, 0o700)
        assert not r.ok and r.error_kind == "checkpoint", r
        assert "not changed" in r.output
        assert (ws / "plain.py").read_text() == "x = 1\ny = 2\nz = 3\n"
        assert "plain.py" not in cps.get(1).files
    if os.geteuid() != 0:                                # root ignores the permission bits
        asyncio.run(go())


def test_a_restore_point_undoes_a_restore():
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.write_file("new0.txt", "v1\n")
        cps.open(2, "two")
        await layer.read_file("plain.py")
        await layer.edit_file("plain.py", "x = 1", "x = 9")
        after = tree_state(ws)
        cps.apply(cps.plan(cps.get(1), fingerprint(ws)), 2)                 # to #1
        assert not (ws / "new0.txt").exists() and b"x = 1" in (ws / "plain.py").read_bytes()
        point = cps.get(2, "restore")
        assert point is not None and set(point.files) == {"new0.txt", "plain.py"}
        cps.apply(cps.plan(point, fingerprint(ws)), 2)                      # undo it
        assert tree_state(ws) == after
    asyncio.run(go())


def test_a_damaged_blob_refuses_the_whole_restore():
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.read_file("plain.py")
        await layer.edit_file("plain.py", "x = 1", "x = 9")
        await layer.read_file("run.sh")
        await layer.edit_file("run.sh", "echo hi", "echo bye")
        h = cps.get(1).files["plain.py"].before
        cps.blobs.path(h).write_bytes(b"tampered")
        before = tree_state(ws)
        try:
            cps.apply(cps.plan(cps.get(1), fingerprint(ws)), 1)
            raise AssertionError("a damaged blob was restored")
        except CheckpointError as exc:
            assert "damaged" in str(exc)
        assert tree_state(ws) == before                   # nothing half-written
    asyncio.run(go())


def test_changes_outside_hx_are_listed():
    """CKP-3's acceptance check, at the store: a file only bash wrote is in
    the outside list, never in the restore."""
    async def go():
        ws, cps, layer = fresh()
        m1 = cps.open(1, "one")
        cps.observe(fingerprint(ws), owner=m1)
        await layer.write_file("made.txt", "hx\n")
        (ws / "f").write_text("x\n")                     # bash: echo x > f
        time.sleep(0.01)
        m2 = cps.open(2, "two")
        cps.observe(fingerprint(ws), owner=m2)
        (ws / "plain.py").write_text("edited in an editor\n")
        plan = cps.plan(cps.get(1), fingerprint(ws))
        assert plan.outside == ["f", "plain.py"] and plan.outside_known, plan.outside
        assert [s.rel for s in plan.steps] == ["made.txt"]
        assert cps.get(1).changed and "f" in cps.get(1).changed
    asyncio.run(go())


def test_an_unwatched_stretch_is_said_to_be_unknown():
    ws, cps, layer = fresh()
    m1 = cps.open(1, "one")
    cps.observe(None, owner=m1)                          # the walk failed, or too many files
    m2 = cps.open(2, "two")
    cps.observe(fingerprint(ws), owner=m2)
    assert cps.get(1).changed is None
    outside, known = cps.outside_since(cps.get(1), fingerprint(ws))
    assert known is False


def test_the_three_way_rule():
    """CKP-4: on disk is the target -> nothing to ask; hx's last write ->
    restore silently; neither -> ask (skipped unless overwritten)."""
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.write_file("scratch.py", "print(1)\n")
        await layer.read_file("plain.py")
        await layer.edit_file("plain.py", "x = 1", "x = 2")
        await layer.read_file("run.sh")
        await layer.edit_file("run.sh", "echo hi", "echo bye")
        (ws / "scratch.py").unlink()                     # bash: rm scratch.py (measurement 8)
        (ws / "run.sh").write_bytes(b"#!/bin/sh\necho edited by a person\n")
        plan = cps.plan(cps.get(1), fingerprint(ws))
        assert plan.unchanged == ["scratch.py"]          # already absent: nothing to ask
        ext = {s.rel: s.external for s in plan.steps}
        assert ext == {"plain.py": False, "run.sh": True}, ext
        ev = cps.apply(plan, 1)                          # headless: skip and say so
        assert ev["skipped"] == ["run.sh"] and b"person" in (ws / "run.sh").read_bytes()
        assert (ws / "plain.py").read_text().startswith("x = 1")
        plan = cps.plan(cps.get(1), fingerprint(ws))
        ev = cps.apply(plan, 1, overwrite={"run.sh"})
        assert (ws / "run.sh").read_bytes() == b"#!/bin/sh\necho hi\n"
        assert stat.S_IMODE((ws / "run.sh").stat().st_mode) == 0o755
    asyncio.run(go())


def test_last_written_survives_a_reload():
    """A resumed session must still know hx's own writes, or every restore
    asks about every file (section 12)."""
    async def go():
        ws, cps, layer = fresh()
        cps.open(1, "one")
        await layer.read_file("plain.py")
        await layer.edit_file("plain.py", "x = 1", "x = 2")
        again = Checkpoints(ws, cps.dir, cps.blobs)
        plan = again.plan(again.get(1), fingerprint(ws))
        assert [(s.rel, s.external) for s in plan.steps] == [("plain.py", False)]
    asyncio.run(go())


def test_fingerprint_sees_a_same_size_rewrite_in_the_hashed_window():
    ws, _, _ = fresh()
    a = fingerprint(ws)
    st = (ws / "plain.py").stat()
    (ws / "plain.py").write_text("x = 7\ny = 2\nz = 3\n")           # same size
    os.utime(ws / "plain.py", ns=(st.st_atime_ns, st.st_mtime_ns))  # same mtime too
    b = fingerprint(ws)
    assert "plain.py" in changed(a, b)


# ---------- CKP-5: garbage collection -------------------------------------------

def test_gc_by_trace_age_keeps_shared_blobs_locked_sessions_and_traces():
    home = Path(tempfile.mkdtemp(prefix="hx-gc-"))
    os.environ["HX_HOME"] = str(home)
    from core import store
    ws = home / "ws"
    ws.mkdir()
    pd = store.project_dir(ws)
    blobs = BlobStore(pd / "checkpoints" / "blobs")
    shared, own, orphan = blobs.put(b"shared"), blobs.put(b"old only"), blobs.put(b"nobody")
    old = time.time() - 40 * 86400

    def session(sid: str, refs: list[str], age: float, lock: bool = False):
        (pd / f"{sid}.jsonl").write_text('{"type": "header"}\n')
        os.utime(pd / f"{sid}.jsonl", (age, age))
        d = pd / "checkpoints" / sid
        d.mkdir(parents=True)
        (d / "0001.json").write_text(json.dumps({"v": 1, "files": {
            f"f{i}": {"before": h} for i, h in enumerate(refs)}}))
        if lock:
            (pd / f"{sid}.lock").write_text(str(os.getpid()))
    session("1000000001-aaaaaa", [shared, own], old)
    session("1000000002-bbbbbb", [shared], time.time())
    session("1000000003-cccccc", [own], old, lock=True)          # running: kept whole
    for p in (pd / "checkpoints" / "blobs").glob("*/*"):
        os.utime(p, (old, old))                                    # past the grace period
    r = store.gc(ws, 30)
    assert r["sessions"] == 1, r
    assert not (pd / "checkpoints" / "1000000001-aaaaaa").exists()
    assert (pd / "checkpoints" / "1000000002-bbbbbb").exists()
    assert (pd / "checkpoints" / "1000000003-cccccc").exists()
    assert blobs.path(shared).exists() and blobs.path(own).exists()
    assert not blobs.path(orphan).exists() and r["blobs"] == 1
    assert (pd / "1000000001-aaaaaa.jsonl").exists()             # R9: never a trace


def test_cleanup_period_days_is_a_validated_setting():
    from core import settings
    home = Path(tempfile.mkdtemp(prefix="hx-set-"))
    f = home / "settings.json"
    f.write_text(json.dumps({"cleanupPeriodDays": 0}))
    try:
        settings.resolve([settings.read(f, "user")], home)
        raise AssertionError("cleanupPeriodDays 0 was accepted")
    except settings.SettingsError as exc:
        assert "cleanupPeriodDays" in str(exc)
    f.write_text(json.dumps({"cleanupPeriodDays": 7}))
    e = settings.resolve([settings.read(f, "user")], home)
    assert e.scalars["cleanupPeriodDays"] == 7
    assert not any("cleanupPeriodDays" in w for w in e.warnings)


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"checkpoints: PASS  ({time.monotonic() - t_all:.1f}s)")
