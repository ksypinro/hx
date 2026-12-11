# Quickstart

Five minutes from install to a first task. Every block marked as run below is
executed by hx's own test suite (`evals/test_docs.py`) against a recorded
model, so the commands and the output shown are real.

## 1. Install and check

<!-- live -->
```bash
pipx install git+https://github.com/ksypinro/hx
mkdir -p ~/.hx && printf 'OPENROUTER_API_KEY=%s\n' "sk-or-..." > ~/.hx/.env && chmod 600 ~/.hx/.env
hx doctor
```

The key lives in `~/.hx/.env`, mode 600, outside every project. `hx doctor`
reads it, never prints it, and tells you if anything else needs fixing.

## 2. A first task, from the shell

<!-- run script=fix-add -->
```bash
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\nassert add(2, 3) == 5\nprint("ok")\n' > test_calc.py
hx -p "test_calc.py fails; fix calc.py so it passes" --permission-mode acceptEdits
python3 test_calc.py
```
<!-- expect: ok -->

`hx -p` runs one task and prints the answer. `--permission-mode acceptEdits`
lets it edit files without asking; commands still go through the gate, and
`python3 test_calc.py` is one a fresh hx allows (it reads, it does not write
outside the folder). For a script, add `--output-format json`: one result
object, with the cost and the path of the session's trace.

## 3. The interactive session

<!-- live -->
```bash
hx
```

Type a message and press Enter. While hx works you can keep typing: a message
sent mid-task steers it at the next step. **Esc** stops the current step;
**Esc Esc** opens `/rewind`. `/help` lists every command, `/cost` the spend so
far, `/context` what is in the model's window. Ctrl+D leaves.

## 4. Pick up where you left off

<!-- run script=fix-add -->
```bash
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\nassert add(2, 3) == 5\nprint("ok")\n' > test_calc.py
hx -p "fix calc.py" --permission-mode acceptEdits > /dev/null
hx sessions
```
<!-- expect: fix calc.py -->

`hx -c` continues the latest session here; `hx -r NAME` a named one;
`--fork-session` continues a copy and leaves the original untouched.

## Next

[Settings](config.md) · [permissions](permissions.md) · [sandbox](sandbox.md) ·
[cost](cost.md) · [MCP servers](mcp.md) · [troubleshooting](troubleshooting.md)
