# Cost

hx counts every model call: input, output, cache reads and writes, and the
cost, with where each number came from (`provider` when the provider reported
it, `table` when hx priced it from `core/models.json`).

- **In a session**: `/cost` shows the total by model, with compaction
  summaries and agents (each subagent's whole run) on their own rows;
  `/context` shows what fills the window, so you can see what a long session
  is paying for.
- **In a script**: `hx -p ... --output-format json` reports `total_cost_usd`
  and `cost_known` in its one result object: the same total as `/cost`, for
  the calls this run made.
- **A limit**: `--max-budget-usd 0.50` is checked before each round: once the
  money already spent reaches it, hx stops before calling the model again.
  It cannot stop a call halfway, so a run can end a round past the limit --
  by up to one round's cost (one model call and the tools it asked for,
  agents included). A model hx has no price for cannot be given a limit; hx
  says so rather than running without one.
- **The model**: `/model NAME` shows the new model's price before it switches.

<!-- run script=fix-add -->
```bash
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\nassert add(2, 3) == 5\nprint("ok")\n' > test_calc.py
hx -p "fix calc.py" --permission-mode acceptEdits --output-format json | python3 -c "import json,sys; r=json.load(sys.stdin); print('cost', r['total_cost_usd'], 'known', r['cost_known'])"
```
<!-- expect: known True -->
