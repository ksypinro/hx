# Chapter 6: context and cost (narration)

About 1½ minutes.

## Scene 1: what's in the window
*`/context` after a task.*
> `/context` shows what the next request will send, by category: the system
> prompt, the tool definitions, the messages, the tool results. It also says
> when hx will compact on its own, and how far its estimates were off last time.

## Scene 2: what it cost
*`/cost`.*
> `/cost` shows each model's requests, tokens and price, and says whether each
> price came from the provider or from hx's own price table.

## Scene 3: compact on purpose
*`/compact` asks first; "1"; the summary; `/context` again.*
> `/compact` replaces the conversation with a summary. The messages and tool
> results fold into a few hundred tokens that keep the task, the cause, and
> what's done. In a session this small the window barely moves, because most
> of it is the system prompt and the tool definitions; and the new figure is an
> estimate until the next request is counted. In a long session the
> conversation is what fills the window, and this is what frees it.

## Scene 4: a hard budget
*`hx -p ... --max-budget-usd 0.002`; it stops; the exit code.*
> For unattended runs, `--max-budget-usd` stops the session once its spending
> crosses the limit. hx checks after each request, so the last request can go
> over: here it stopped at $0.0031 against $0.002. The result says why it
> stopped, and the exit code, 1, tells a script it stopped early.
