"""M15/M16 -- the TUI's side of slash commands.

M16 moved the registry into the engine (core/commands.py, K1): every front end
parses and dispatches with the same table. What stays here is what only a
terminal can do: the key list /help prepends, and the front end's part of a
command -- a confirmation before /compact and /model, $PAGER for /diff,
$EDITOR for /memory edit N, and replacing the session for /clear and /resume.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

KEYS = """keys
  Enter          send; while hx works, queue it (it enters after the current tool batch)
  Esc            interrupt; in a dialog: No
  Ctrl+C         interrupt; at the prompt: clear, then exit on a second press
  Ctrl+D         exit, on an empty line
  Shift+Tab      default -> acceptEdits -> plan -> default
  \\ Enter        a newline (Ctrl+J too; Alt+Enter only at an idle prompt)
  Up Down Ctrl+R history of this project; search it. Up on an empty line takes back a queued message
  Ctrl+G Ctrl+O  edit in $EDITOR; the full transcript in $PAGER
  !cmd  @path    run a command yourself; attach a file -- both reach the model as data
  a line starting with a space is not saved in the history"""
