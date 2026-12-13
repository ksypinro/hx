# The hx video tutorial

Thirteen short chapters, one feature area each. Every chapter is a
[VHS](https://github.com/charmbracelet/vhs) tape: a script of keystrokes that
renders to an MP4, so any chapter can be re-recorded exactly after hx changes.

| | chapter | shows |
|---|---|---|
| 00 | introduction | one task from failing tests to a fix, `/cost`, `hx sessions` |
| 01 | install and check | `hx --version`, `hx doctor`, `hx config` |
| 02 | a first task | the banner, tools, an approval, `/status` |
| 03 | safety | `hx permissions check`, deny rules, the credential floor, the sandbox, modes |
| 04 | undo | `/diff`, Esc Esc, checkpoints, restoring code |
| 05 | sessions | `--name`, `hx -r`, `/branch`, `/resume`, `hx replay` |
| 06 | context and cost | `/context`, `/cost`, `/compact`, `--max-budget-usd` |
| 07 | memory, commands, skills | `/init`, HX.md, `/memory`, a custom `/check`, `/skills` |
| 08 | hooks | user hooks (PreToolUse, Stop), project hooks, `hx trust` |
| 09 | subagents | `/agents`, `explore`, a custom `reviewer`, agent costs |
| 10 | MCP | `hx mcp add/list/get`, `/mcp`, approving MCP tools |
| 11 | print mode | `-p`, pipes, `json` and `stream-json`, `dontAsk` in CI |
| 12 | hx evolves itself | a replay of a real evolution round, from traces to an installed rule |

Each chapter folder holds its tape (`chNN.tape`), its narration
(`narration.md`, to record over the video), and whatever the chapter needs:
a scripted model (`script.json`), files for the demo home (`home/`) or project
(`shop/`), or a `setup.sh`.

## The model in these videos is scripted

hx has a provider, `script`, that plays back replies from a JSON file instead
of calling a model (`core/scripted.py`). Every chapter except 01 and 12 uses
one, so the takes are identical and cost nothing. Everything else on screen is
hx itself: the tools run, the permission gate decides, the sandbox enforces,
the session files are written. The banner says `script:… via script`, and the
narration says so too. Chapter 12 calls no model: it replays the recorded
evolution round from `evolve/rounds/r2`.

Subagents start with an empty history, so a script routes them by their
system prompt (`"routes"` in `ch09/script.json`).

## The film

`film/` joins everything into one video for the project's front page: an
animated introduction, then for each chapter a card listing what it shows
followed by the chapter itself, then an outro with the install commands.

The intro, cards and outro are drawn by `film/scenes.html` on a canvas, one
frame at a time in headless Chrome (each frame depends only on its time, so a
render is repeatable), and encoded by ffmpeg. The cards' bullets are in
`film/chapters.json`. Render the chapters first, then:

```sh
python3 tutorial/film/film.py                          # about 10 minutes
python3 tutorial/film/film.py --stills intro:11 card:4.5:7   # check single frames
python3 tutorial/film/film.py --teaser docs/media/hx-intro.gif   # the README's animated intro
```

It writes `film/out/hx-film.mp4` (1600×1000) and `film/out/hx-film-readme.mp4`,
a 1280×800 copy under 10 MB, the size GitHub accepts for a video dragged into
a README or issue on a free plan.

## Rendering

Needs `vhs` (`brew install vhs`) and `jq`.

```sh
sh tutorial/lib/install.sh     # install this checkout's hx into /tmp/hx-tutorial-venv
sh tutorial/render.sh          # all chapters, about 15 minutes
sh tutorial/render.sh ch08     # one chapter
```

Run it from anywhere; the videos land in `tutorial/chNN/out/` (ignored by git),
with a few screenshots per chapter to check the timing.

The tapes run the installed copy of hx, not `./hx`, because the checkout's
`.env` may hold real keys. Every chapter starts from `lib/env.sh`, which
rebuilds a throwaway demo in `/tmp/hx-demo`: a small `shop` project with a
coupon bug (`lib/shop`), and a fresh home directory, so nothing from your own
`~/.hx` and nothing of your username shows on screen. Re-run `install.sh` after
changing hx's code.

The banner shows `hx 1.5.0 (unknown)` unless hx is built with
`evals/release.py`, which records the commit.
