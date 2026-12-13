# Chapter 8: hooks (narration)

About 2 minutes.

## Scene 1: your hooks
*`cat ~/.hx/settings.json`.*
> Hooks are programs hx runs at fixed points: before a tool, after it, when the
> model wants to stop. They use Claude Code's settings format, so existing
> hooks work unchanged. Here: one blocks `rm -rf`, and one won't let the
> session end while tests fail.

## Scene 2: an untrusted folder
*The trust prompt; "n".*
> This repository also ships a hook of its own in `.hx/`. hx won't run a
> repository's hooks until you've trusted the folder, so it shows what it
> found and asks. I say no for now. My own hooks still load.

## Scene 3: hooks at work
*`rm -rf build` blocked; "stop rejected"; hx fixes the tests; `/hooks`.*
> The `rm -rf` never runs: the hook refused it and told the model why. Then the
> model tries to finish, and the Stop hook sends it back: the tests still fail.
> So it fixes them, and only then stops. `/hooks` lists every hook and where it
> came from.

## Scene 4: trusting a repository
*`cat .hx/settings.json`; `hx trust --list`; `hx trust --yes`; `hx permissions`.*
> I read the project's hook, then trust the folder. Trust is pinned to the
> files' contents: if anyone changes them, hx asks again. The project's
> settings are now a layer of their own.
