# Chapter 9: subagents (narration)

About 1½ minutes.

## Scene 1: an agent of your own
*`cat ~/.hx/agents/reviewer.md`; `/agents`.*
> A subagent is a fresh hx with its own context, used for one job. `explore`
> and `general` are built in; `reviewer` is mine, in Claude Code's format.
> `/agents` shows what each may use. My file asks for the Agent tool, and hx
> says plainly it didn't apply that: a definition can make an agent do less
> than its parent, never more.

## Scene 2: delegating
*The task; `explore` returns a report; the fix; `reviewer` checks it.*
> hx sends an explore agent to find where the coupon is applied. The agent's
> searches stay in its own context; only its report comes back. hx fixes the
> line, then asks the reviewer, which runs the diff and the tests itself.

## Scene 3: the bill includes them
*`/cost`: "agents (their whole runs)".*
> `/cost` counts the subagents' runs too, so delegation never hides spending.
