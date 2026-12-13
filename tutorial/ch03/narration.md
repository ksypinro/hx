# Chapter 3: safety (narration)

About 1½ minutes.

## Scene 1: one gate, and rules you write
*`hx permissions check bash "git push origin main"`, then a deny rule.*
> Every tool call goes through one gate, which runs it, asks you, or refuses.
> `hx permissions check` shows the decision and why: a `git push` is asked in
> every mode. Add a deny rule, and the same check now says deny. A deny beats
> every allow.

## Scene 2: three things hx won't do for you
*The task; `pip install` asks; Esc declines.*
> I ask for three risky things. Installing a package reaches the network, so
> it asks. I say no.
> *`.env` refused; the write to `../notes.txt` fails.*
> `.env` holds credentials, and no tool may read it, in any mode. The note
> outside the project is a command the gate allows, but it runs inside the
> macOS sandbox, which only lets it write in this folder. Two layers: policy
> decides what to try, and the sandbox limits what any command can do.

## Scene 3: modes
*Shift+Tab cycles the footer: acceptEdits, plan, default. `/permissions`.*
> Shift+Tab cycles the mode: default asks before edits, acceptEdits doesn't,
> and plan changes nothing until you approve a plan. `/permissions` lists the
> mode and every rule with its source. With Docker running, `--sandbox docker`
> puts each session in its own container.
