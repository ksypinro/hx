# How hx was built: one episode per milestone

hx was built in milestones, M0 to M22, and each one is a git tag. This series
gives each milestone an episode, a video drawn from that tag's own code, and a
lab where you build it yourself.

| Episode | Milestone | Status |
|---|---|---|
| [M0](m0/) | The walking skeleton: seven crude parts, wired end to end | [episode](https://ksypinro.github.io/agent-harness-engineering/walkThrough/video/m0-walking-skeleton.mp4) (17 min), [lab](m0/lab.md) |
| M1 to M22 | | planned |

## The shape of an episode

Every episode is drawn around one architecture diagram.

1. **Why this milestone.** It opens with the problem the milestone solves, before
   any code.
2. **The design, in outline.** First the context view: hx, who uses it, and what
   it talks to. Then every part of the milestone appears as a dashed ghost,
   numbered in build order. One turn runs through the diagram, and the list of
   what "done" means appears beside it.
3. **Part by part.** Each part follows the same four steps:
   - **Card.** What the part must do in this milestone, what it talks to, why it
     is built this way, and what it leaves out on purpose, each gap tagged with
     the milestone that closes it.
   - **Code.** The real lines from the tag, stepped through with notes.
   - **Demo.** A terminal recording of the part working on its own.
   - **Zoom out.** The part turns solid on the diagram, and its arrows light up.
     A panel says what hx can do now, and the done-list ticks.
4. **The map.** Every shortcut the milestone took is pinned on the diagram, with
   the milestone that fixes it. Then the next milestone's part appears.

## What keeps it honest

- **Real numbers only.** The episode's `data.py` reads line counts, imports, test
  output and results from the tag. The results are the committed snapshots,
  never a figure made up for the slide.
- **Arrows are checked.** Each arrow on the diagram names the imports behind it.
  The renderer refuses to start if one of those imports is not in the tag's code.
- **No paid calls.** Old code runs from a `git archive` copy of its tag, so the
  checkout's `.env` is never in reach, and every key variable is unset. Where an
  episode needs a model, it replays recorded moves from M1's G1 fixture: Claude
  Sonnet 4.5's real answers, with every command run for real.

## Building an episode

You need Google Chrome, `ffmpeg`, `vhs` and `jq`, plus the tutorial venv, which
holds Python and hx's libraries. Run everything from the hx checkout's root.

```sh
sh tutorial/lib/install.sh                        # the venv, at /tmp/hx-tutorial-venv
python3 tutorial/milestones/m0/data.py            # facts from the tag -> m0/out/data.js
sh tutorial/milestones/lib/record.sh m0           # terminal demos -> m0/demos/out/
python3 tutorial/milestones/lib/render.py m0      # the episode -> m0/out/m0.mp4
```

`render.py` caches each shot under a hash of everything it depends on, so after
an edit only the changed shots render again. Two options help while editing:

- `--stills ID:T ...` writes single frames.
- `--narration` writes the caption script, `m0/narration.md`.

Everything in `out/` is generated and ignored by git.

## Files

| Path | What it does |
|---|---|
| `lib/engine.js` | Draws every kind of shot on a canvas: the diagram and its camera, cards, code, tables, captions. Where a caption would go too fast to read, it holds the shot still until there has been time, at 15 characters a second. |
| `lib/render.py` | Renders each shot through headless Chrome (`tutorial/film/film.py`), lays captions over the demos, and joins the segments into one video. |
| `lib/prepare.sh` | Writes a clean copy of a tag to `/tmp/hx-build/<tag>`, plus the episode's extras. |
| `lib/env.sh`, `lib/record.sh` | Set up the demo shell (that copy, no keys, a throwaway home) and record the tapes. |
| `m0/episode.js` | The episode itself: the diagram, the parts, and every shot with its captions. |
| `m0/data.py` | Reads the facts from the tag, and runs M0's tests and the free replay to check them. |
| `m0/play.py`, `m0/setup.sh` | `main.py` with one line changed, so that M0 runs on recorded moves. |
| `m0/demos/*.tape` | The terminal demos, one per part. |
| `m0/lab.md`, `m0/lab/` | The lab: a starter folder, and a checker for each part. |
