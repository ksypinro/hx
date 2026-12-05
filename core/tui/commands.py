"""M15 -- the slash-command registry (spec CMD-5; walkthrough section 18).

M15 builds the input side of / -- recognised only at the start of the input,
completed from this registry, waiting for the exchange to end when typed
mid-turn -- with three commands in it. M16 fills it (CMD-1).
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


async def _help(ui, rest: str) -> None:
    lines = KEYS.splitlines() + ["commands"] + \
        [f"  {k:<14} {v[0]}" for k, v in sorted(ui.commands.items())]
    ui.commit([ui.style.paint(x, "dim") for x in lines])


async def _permissions(ui, rest: str) -> None:
    p = ui.s.permissions
    out = [f"mode       {p.mode}   (ring: {' -> '.join(p.ring())})",
           f"trust      {p.eff.trust}"]
    for tier in ("deny", "ask", "allow"):
        for r in p.rules[tier]:
            out.append(f"{tier:<10} {r.raw:<40} {r.path or r.source}")
    if len(out) == 2:
        out.append("no rules: the mode decides (hx permissions for the full listing)")
    ui.commit(out)


async def _exit(ui, rest: str) -> None:
    ui.exit("closed")


COMMANDS = {
    "/help": ("keys and commands", _help),
    "/permissions": ("the mode and every rule, with its source", _permissions),
    "/exit": ("close the session", _exit),
}
