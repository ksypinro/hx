# Chapter 4: undo anything (narration)

About 1 minute.

## Scene 1: a change across three files
*A rename across pricing.py, cart.py and the tests.*
> In acceptEdits mode hx renames a function across three files without asking.

## Scene 2: see it
*`/diff`.*
> `/diff` shows the working tree's changes. It's for me; it is never sent to
> the model.

## Scene 3: take it back
*Esc Esc opens the checkpoint list; pick #1; "Restore code".*
> Every message opens a checkpoint. Esc Esc lists them. I pick the message and
> restore the code, the conversation, or both. Here, just the code.

## Scene 4: as if it never happened
*`git status` is clean; `line_total` is back.*
> The three files are back, byte for byte. A change made through `bash` rather
> than hx's edit tools would be listed as not restorable, instead of being
> silently skipped.
