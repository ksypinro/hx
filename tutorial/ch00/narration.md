# Introduction: hx in one minute (narration)

About 1 minute. Say once, early: **the model's replies in these videos are
scripted**, so every take is the same and costs nothing. Everything else on
screen is hx itself: the tools, the permission gate, the sandbox, the records.
With your own key you get a real model in the same place.

## Scene 1: a failing test
*`python3 -m unittest`: FAILED (failures=2).*
> A tiny shop: a pricing function and three tests, two of them failing.

## Scene 2: one sentence of instruction
*`hx "The coupon tests fail. Find out why and fix it." --permission-mode acceptEdits`*
> I start hx with a task. It runs the tests, reads the code, makes a one-line
> edit, and runs the tests again. Every step shows on screen as it happens:
> the command, the file it read, the diff it made.

## Scene 3: what it cost
*`/cost`*
> `/cost` shows every request, its tokens and its price, and where each number
> came from.

## Scene 4: every session is a file
*`hx sessions`, `git diff --stat`*
> The session is a file I can list, resume, fork or replay later. The change
> is an ordinary diff in my repository.
>
> The rest of the series: install, a first task, safety, undo, sessions, cost,
> memory and commands, hooks, subagents, MCP, scripting, and how hx improves
> itself.
