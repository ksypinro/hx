# Chapter 5: sessions (narration)

About 1½ minutes.

## Scene 1: a named session
*`hx -p ... --name coupon-fix`, `hx sessions`.*
> A session can have a name. `hx sessions` lists this project's sessions, with
> what each one cost.

## Scene 2: resume it
*`hx -r coupon-fix`, then a follow-up question.*
> `hx -r` resumes it by name. hx rebuilds the conversation from its file, so
> the follow-up question has the whole history behind it.

## Scene 3: branch it
*`/branch decimal-idea`, a different idea, `/resume`.*
> `/branch` forks the session and switches to the copy. I can explore an idea
> there; the original's file is never written again. `/resume` lists both.

## Scene 4: replay it
*`hx sessions` shows the fork; `hx replay` says identical.*
> `hx replay` re-runs a recorded session with the model's replies held fixed,
> and checks that hx makes exactly the same calls. "Identical" means the
> record and the harness agree.
