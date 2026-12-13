# Chapter 7: memory, commands and skills (narration)

About 2 minutes.

## Scene 1: memory
*`/init` drafts HX.md.*
> `/init` asks hx to read the project and write `HX.md`: how to run the tests,
> the rules a contributor must follow. It's an ordinary file. Edit it, commit
> it. hx loads it at the start of every session in this folder.

## Scene 2: a command of your own
*`cat ~/.hx/commands/check.md`; a new session; `/memory`; `/check`.*
> A command is a Markdown file in `~/.hx/commands`, or `.hx/commands` in the
> project. The new session's banner shows HX.md loaded, and `/memory` lists it.
> `/check` sends the file's text as the message: run the tests, and explain
> each failure against HX.md's rules. The answer cites the money rule hx wrote
> in the last session.

## Scene 3: skills
*`/skills`; "Fix the failing tests."; the skill loads; its script runs.*
> A skill is a folder of instructions and scripts that hx loads only when a
> task needs it; the system prompt carries just its name and one line. For a
> tests task hx loads `python-tests`, and the skill says to run its own script,
> which prints one line per failure instead of the whole traceback.
