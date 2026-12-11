# Sessions, checkpoints and rewind

Every session is a file: `~/.hx/projects/<project>/<session>.jsonl`, an
append-only record of every message, tool call, decision and cost. It is what
makes the rest possible.

- **Checkpoints.** Before hx's own edit tools first change a file in a
  message, the file is saved. `/rewind` (or Esc Esc) lists your messages; pick
  one and restore the code, the conversation or both. Changes made by `bash`
  are listed honestly as not restorable by checkpoint.
- **Resume.** `hx -c` continues the latest session in this folder; `hx -r ID`
  or `hx -r NAME` a particular one. The session is replayed from its file
  first, so it continues exactly where it stopped.
- **Fork.** `--fork-session` (or `/branch`) continues a copy; the original's
  file is never written again.
- **List.** `hx sessions` shows this project's sessions with their names,
  sizes and costs.

<!-- run script=fix-add -->
```bash
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\nassert add(2, 3) == 5\nprint("ok")\n' > test_calc.py
hx -p "fix calc.py" --name first-fix --permission-mode acceptEdits > /dev/null
hx sessions
```
<!-- expect: first-fix -->

Checkpoints are collected after `cleanupPeriodDays` (30); session files are
never collected.
