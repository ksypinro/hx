#!/usr/bin/env python3
"""Render one milestone episode.

    python3 tutorial/milestones/lib/render.py m0                  # the whole episode
    python3 tutorial/milestones/lib/render.py m0 --stills p1-card:20 hld-turn:8
    python3 tutorial/milestones/lib/render.py m0 --narration      # write m0/narration.md

Canvas shots are drawn by engine.js in headless Chrome, one frame at a time,
through the film's DevTools driver (tutorial/film/film.py). Video shots are the
terminal demos from VHS: padded to the canvas size, faded, with the caption
band laid over them. Each finished segment is cached in <episode>/out/segments
under a hash of everything it depends on, so changing one shot re-renders
only that shot. Needs Google Chrome and ffmpeg.
"""
import argparse, hashlib, json, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "film"))
import film                                                    # noqa: E402

HOLD = 1.2           # a demo holds its last frame this long before fading out


def sha(*parts) -> str:
    h = hashlib.sha1()
    for p in parts:
        h.update(p if isinstance(p, bytes) else str(p).encode())
    return h.hexdigest()[:16]


def video_segment(page, shot, src, dest, work):
    """A VHS demo, faded in and out, on the canvas with the caption band over it."""
    d = film.duration(src) + HOLD
    say = shot["say"]
    pngs = []
    band = work / f"{shot['id']}-band.png"
    band.write_bytes(film.frame_png(page, shot["id"], -1, {"overlay": True}))
    for i, (t0, _) in enumerate(say):
        p = work / f"{shot['id']}-cap{i}.png"
        p.write_bytes(film.frame_png(page, shot["id"], t0 + .5, {"overlay": True}))
        t1 = say[i + 1][0] if i + 1 < len(say) else d
        pngs.append((p, t0, min(t1, d)))
    inputs = ["-i", str(src), "-framerate", str(film.FPS), "-loop", "1", "-i", str(band)]
    for p, _, _ in pngs:
        inputs += ["-framerate", str(film.FPS), "-loop", "1", "-i", str(p)]
    base = film.BASE
    chain = [f"[0:v]scale=1600:880,setsar=1,tpad=stop_mode=clone:stop_duration={HOLD},"
             f"fade=t=in:st=0:d=0.4:color={base},fade=t=out:st={d - .45:.2f}:d=0.45:color={base},"
             f"pad=1600:1000:0:0:color={base}[v0]", "[v0][1:v]overlay=0:0[v1]"]
    for i, (_, t0, t1) in enumerate(pngs):
        chain.append(f"[v{i + 1}][{i + 2}:v]overlay=0:0:enable='between(t,{t0:.2f},{t1:.2f})'[v{i + 2}]")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *inputs, "-filter_complex", ";".join(chain),
                    "-map", f"[v{len(pngs) + 1}]", "-t", f"{d:.2f}", *film.X264, str(dest)], check=True)
    return d


def narration(ep_dir, shots, title):
    lines = [f"# {title}: narration", "",
             "The episode's captions, shot by shot, as a script for a voice-over. Times are",
             "seconds from the start of each shot. Written by `lib/render.py --narration`",
             "from `episode.js`: edit the captions there, then regenerate this file.", ""]
    for s in shots:
        if s["src"]:
            src = ep_dir / s["src"]
            length = f"{film.duration(src) + HOLD:.0f} s" if src.exists() else "not recorded yet"
            lines.append(f"## {s['id']} · terminal demo, {length}")
        else:
            lines.append(f"## {s['id']} · {s['kind']}, {s['dur']:.0f} s")
        lines.append("")
        for t0, text in s["say"]:
            lines.append(f"- **{t0:5.1f}** {text.replace('`', '')}")
        lines.append("")
    (ep_dir / "narration.md").write_text("\n".join(lines))
    print(ep_dir / "narration.md")


def reading_speed(shots, ep_dir):
    """Captions shown too briefly to read: more than 17 characters a second."""
    for s in shots:
        dur = s.get("dur") or (film.duration(ep_dir / s["src"]) + HOLD if (ep_dir / s["src"]).exists() else None)
        for i, (t0, text) in enumerate(s["say"]):
            t1 = s["say"][i + 1][0] if i + 1 < len(s["say"]) else dur
            if t1 and len(text) / max(t1 - t0, .1) > 17:
                print(f"  fast caption: {s['id']} @ {t0}: {len(text)} chars in {t1 - t0:.1f} s")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("episode", help="the episode folder's name, e.g. m0")
    ap.add_argument("--stills", nargs="*", metavar="SHOT:T", help="write single frames to <episode>/out/stills")
    ap.add_argument("--narration", action="store_true", help="write <episode>/narration.md from the captions")
    ap.add_argument("--force", action="store_true", help="re-render every segment, ignoring the cache")
    args = ap.parse_args()
    ep_dir = HERE.parent / args.episode
    if not (ep_dir / "out" / "data.js").exists():
        raise SystemExit(f"render: no data yet -- run: python3 tutorial/milestones/{args.episode}/data.py")
    out = ep_dir / "out"
    with film.Chrome(ep_dir / "episode.html") as page:
        broken = page.eval("window.LOAD_ERRORS.length ? window.LOAD_ERRORS : (window.EPISODE ? null : ['episode.js set no EPISODE'])")
        if broken:
            raise SystemExit("render: the episode page did not load:\n  " + "\n  ".join(broken))
        bad = page.eval("window.CHECK()")
        if bad:
            raise SystemExit("render: the diagram shows arrows the code does not have:\n  " + "\n  ".join(bad))
        shots = page.eval("window.SHOTS()")
        title = page.eval("`${EPISODE.code} · ${EPISODE.title}`")
        if args.narration:
            return narration(ep_dir, shots, title)
        if args.stills is not None:
            (out / "stills").mkdir(parents=True, exist_ok=True)
            for spec in args.stills:
                sid, t = spec.rsplit(":", 1)
                p = out / "stills" / f"{sid}-{float(t):05.1f}.png"
                p.write_bytes(film.frame_png(page, sid, float(t), {}))
                print(p)
            return
        missing = [s["src"] for s in shots if s["src"] and not (ep_dir / s["src"]).exists()]
        if missing:
            raise SystemExit("render: record the demos first (vhs, from the hx root):\n  "
                             + "\n  ".join(f"vhs tutorial/milestones/{args.episode}/{Path(m).parent.parent.name}/"
                                           f"{Path(m).stem}.tape" for m in missing))
        seg = out / "segments"
        seg.mkdir(parents=True, exist_ok=True)
        common = sha((HERE / "engine.js").read_bytes(), (out / "data.js").read_bytes(),
                     page.eval("JSON.stringify({...EPISODE, shots: null})"))
        parts, t0, total = [], time.time(), 0.0
        for s in shots:
            spec = page.eval(f"JSON.stringify(EPISODE.shots.find(v => v.id === {json.dumps(s['id'])}))")
            src = ep_dir / s["src"] if s["src"] else None
            key = sha(common, spec, src.read_bytes() if src else b"")
            dest, stamp = seg / f"{s['id']}.mp4", seg / f"{s['id']}.key"
            if args.force or not dest.exists() or not stamp.exists() or stamp.read_text() != key:
                if src:
                    video_segment(page, s, src, dest, seg)
                else:
                    film.render_segment(page, s["id"], {}, s["dur"], dest)
                stamp.write_text(key)
                state = "rendered"
            else:
                state = "cached"
            d = film.duration(dest)
            total += d
            print(f"  {s['id']:<12} {d:6.1f} s  {state:<8}  {time.time() - t0:5.0f} s elapsed")
            parts.append(dest)
    listing = seg / "parts.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts))
    final = out / f"{args.episode}.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-c", "copy", "-movflags", "+faststart", str(final)], check=True)
    print(f"episode  {final}  {film.duration(final) / 60:.1f} min  {final.stat().st_size / 1e6:.1f} MB")
    reading_speed(shots, ep_dir)


if __name__ == "__main__":
    main()
