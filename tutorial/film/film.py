#!/usr/bin/env python3
"""Render the hx introduction film.

    python3 tutorial/film/film.py                 # the whole film
    python3 tutorial/film/film.py --stills intro:3,9 card:4:2 outro:6
                                                  # single frames, to check a layout
    python3 tutorial/film/film.py --teaser docs/media/hx-intro.gif
                                                  # the intro as a GIF for the README

The film is an animated intro, then for each chapter a card listing what the
chapter shows followed by the chapter's own video, then an outro. The intro,
cards and outro are drawn by scenes.html in headless Chrome, one frame at a
time (every frame is a pure function of time, so a render is repeatable), and
piped into ffmpeg. The chapter videos come from tutorial/render.sh.

Needs Google Chrome and ffmpeg; nothing else is installed. Chrome is driven
over the DevTools protocol by the small WebSocket client below.
"""
import argparse, base64, json, os, shutil, socket, struct, subprocess, sys, tempfile, time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
TUT = HERE.parent
OUT = HERE / "out"
FPS = 25
BASE = "0x1e1e2e"          # the chapter videos' background: segments meet on it
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
X264 = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-an", "-movflags", "+faststart"]


class Page:
    """Just enough of a WebSocket client to call DevTools methods on one page."""

    def __init__(self, ws_url):
        hostport, path = ws_url[len("ws://"):].split("/", 1)
        host, port = hostport.split(":")
        self.s = socket.create_connection((host, int(port)))
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
                        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                        "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.s.recv(4096)
        head, rest = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise SystemExit(f"film: Chrome refused the DevTools connection: {head[:200]!r}")
        self.buf = bytearray(rest)
        self.n = 0

    def _exact(self, n):
        while len(self.buf) < n:
            chunk = self.s.recv(1 << 20)
            if not chunk:
                raise SystemExit("film: Chrome closed the DevTools connection")
            self.buf += chunk
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _send(self, text):
        data = text.encode()
        n, mask = len(data), os.urandom(4)
        head = bytearray([0x81])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        self.s.sendall(bytes(head) + mask + masked)

    def _recv(self):
        msg = bytearray()
        while True:
            b0, b1 = self._exact(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            if b1 & 0x80:
                self._exact(4)
            payload = self._exact(n)
            if b0 & 0x0F in (0x9, 0xA):        # ping/pong
                continue
            msg += payload
            if b0 & 0x80:
                return msg.decode()

    def call(self, method, **params):
        self.n += 1
        self._send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self._recv())
            if m.get("id") == self.n:
                if "error" in m:
                    raise SystemExit(f"film: {method}: {m['error']}")
                return m["result"]

    def eval(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise SystemExit(f"film: the page threw: {r['exceptionDetails'].get('exception', {}).get('description', r)}")
        return r["result"].get("value")


class Chrome:
    """Headless Chrome on one page: scenes.html, or any page with the same
    window.READY / window.frame() contract (the milestone episodes reuse it)."""

    def __init__(self, html=None):
        self.html = Path(html).resolve() if html else HERE / "scenes.html"

    def __enter__(self):
        if not Path(CHROME).exists():
            raise SystemExit(f"film: no Chrome at {CHROME} (set CHROME=...)")
        self.profile = tempfile.mkdtemp(prefix="hx-film-chrome-")
        url = self.html.as_uri()
        self.proc = subprocess.Popen(
            [CHROME, "--headless=new", f"--user-data-dir={self.profile}", "--remote-debugging-port=0",
             "--window-size=1600,1000", "--force-device-scale-factor=1", "--hide-scrollbars",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions", url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = Path(self.profile) / "DevToolsActivePort"
        for _ in range(200):
            if port_file.exists() and port_file.read_text().strip():
                break
            time.sleep(.05)
        port = port_file.read_text().split()[0]
        for _ in range(100):
            pages = [t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
                     if t.get("type") == "page" and t.get("url", "").endswith(self.html.name)]
            if pages:
                break
            time.sleep(.05)
        self.page = Page(pages[0]["webSocketDebuggerUrl"])
        for _ in range(100):
            if self.page.eval("typeof window.READY !== 'undefined'"):
                break
            time.sleep(.05)
        self.page.eval("window.READY")
        return self.page

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.profile, ignore_errors=True)


def frame_png(page, scene, t, data):
    url = page.eval(f"window.frame({json.dumps(scene)}, {t:.5f}, {json.dumps(data)})")
    return base64.b64decode(url.split(",", 1)[1])


def render_segment(page, scene, data, seconds, dest):
    page.eval(f"window.DATA = {json.dumps(data)}")
    ff = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "png",
                           "-framerate", str(FPS), "-i", "-", *X264, str(dest)], stdin=subprocess.PIPE)
    for k in range(round(seconds * FPS)):
        png = page.eval(f"window.frame({json.dumps(scene)}, {k / FPS:.5f}, window.DATA)")
        ff.stdin.write(base64.b64decode(png.split(",", 1)[1]))
    ff.stdin.close()
    if ff.wait():
        raise SystemExit(f"film: ffmpeg failed on {dest}")


def render_teaser(page, chapters, seconds, dest, fps=12):
    """The intro as a GIF. GIF stores only what changes between frames, so the
    sky is held still; the intro's last fade is cut, so it ends on the tour."""
    page.eval("window.STILL = true")
    page.eval(f"window.DATA = {json.dumps({'chapters': chapters})}")
    vf = (f"scale=800:-2:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];"
          "[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle")
    dest.parent.mkdir(parents=True, exist_ok=True)
    ff = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "png",
                           "-framerate", str(fps), "-i", "-", "-vf", vf, "-loop", "0", str(dest)],
                          stdin=subprocess.PIPE)
    for k in range(round((seconds - 1.2) * fps)):
        png = page.eval(f"window.frame('intro', {k / fps:.5f}, window.DATA)")
        ff.stdin.write(base64.b64decode(png.split(",", 1)[1]))
    ff.stdin.close()
    if ff.wait():
        raise SystemExit(f"film: ffmpeg failed on {dest}")
    page.eval("window.STILL = false")
    print(f"teaser   {dest}  {dest.stat().st_size / 1e6:.1f} MB")


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return float(out)


def prepare_chapter(src, dest):
    """Fade the chapter in from, and out to, the cards' background, holding its last frame."""
    hold, d = 1.2, duration(src)
    vf = (f"tpad=stop_mode=clone:stop_duration={hold},"
          f"fade=t=in:st=0:d=0.5:color={BASE},fade=t=out:st={d + hold - .6:.2f}:d=0.6:color={BASE},"
          "scale=1600:1000,setsar=1")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-vf", vf, *X264, str(dest)], check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stills", nargs="*", metavar="SCENE:T[:CHAPTER]",
                    help="write single frames to tutorial/film/out/stills instead of the film")
    ap.add_argument("--teaser", metavar="GIF",
                    help="write the intro as a small GIF (a still sky, 800 px, 12 fps) instead of the film")
    ap.add_argument("--readme-mb", type=float, default=9.5,
                    help="size limit for the README copy (GitHub: 10 MB per video on free plans)")
    args = ap.parse_args()
    chapters = json.loads((HERE / "chapters.json").read_text())
    OUT.mkdir(exist_ok=True)

    with Chrome() as page:
        lens = page.eval("window.LEN")
        if args.stills is not None:
            (OUT / "stills").mkdir(exist_ok=True)
            for spec in args.stills:
                scene, t, *rest = spec.split(":")
                data = {"chapters": chapters, "index": int(rest[0]) if rest else 0}
                name = f"{scene}-{rest[0] + '-' if rest else ''}{float(t):05.1f}.png"
                (OUT / "stills" / name).write_bytes(frame_png(page, scene, float(t), data))
                print(OUT / "stills" / name)
            return
        if args.teaser:
            render_teaser(page, chapters, lens["intro"], Path(args.teaser).resolve())
            return

        missing = [c["num"] for c in chapters if not (TUT / f"ch{c['num']}" / "out" / f"ch{c['num']}.mp4").exists()]
        if missing:
            raise SystemExit(f"film: render these chapters first (sh tutorial/render.sh): {', '.join(missing)}")
        seg = OUT / "segments"
        seg.mkdir(exist_ok=True)
        parts = []
        t0 = time.time()
        render_segment(page, "intro", {"chapters": chapters}, lens["intro"], seg / "intro.mp4")
        parts.append(seg / "intro.mp4")
        print(f"intro    {time.time() - t0:5.0f} s")
        for i, c in enumerate(chapters):
            render_segment(page, "card", {"chapters": chapters, "index": i}, lens["card"], seg / f"card{c['num']}.mp4")
            prepare_chapter(TUT / f"ch{c['num']}" / "out" / f"ch{c['num']}.mp4", seg / f"ch{c['num']}.mp4")
            parts += [seg / f"card{c['num']}.mp4", seg / f"ch{c['num']}.mp4"]
            print(f"ch{c['num']}     {time.time() - t0:5.0f} s")
        render_segment(page, "outro", {"chapters": chapters}, lens["outro"], seg / "outro.mp4")
        parts.append(seg / "outro.mp4")

    listing = seg / "parts.txt"
    listing.write_text("".join(f"file '{p.name}'\n" for p in parts))
    film = OUT / "hx-film.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                    "-c", "copy", "-movflags", "+faststart", str(film)], check=True)
    total = duration(film)
    print(f"film     {film}  {total / 60:.1f} min  {film.stat().st_size / 1e6:.1f} MB")

    # A copy small enough to attach to a GitHub README: two-pass at the bitrate that fits.
    readme = OUT / "hx-film-readme.mp4"
    kbps = int(args.readme_mb * 8e3 / total * .97)
    common = ["-vf", "scale=1280:800:flags=lanczos", "-c:v", "libx264", "-preset", "slow", "-b:v", f"{kbps}k",
              "-pix_fmt", "yuv420p", "-r", str(FPS), "-an"]
    passlog = str(seg / "pass")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(film), *common, "-pass", "1",
                    "-passlogfile", passlog, "-f", "mp4", os.devnull], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(film), *common, "-pass", "2",
                    "-passlogfile", passlog, "-movflags", "+faststart", str(readme)], check=True)
    print(f"readme   {readme}  {readme.stat().st_size / 1e6:.1f} MB at {kbps} kb/s")


if __name__ == "__main__":
    main()
