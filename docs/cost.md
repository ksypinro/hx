# Cost

hx counts every model call: input, output, cache reads and writes, and the
cost, with where each number came from (`provider` when the provider reported
it, `table` when hx priced it from `core/models.json`).

- **In a session**: `/cost` shows the total by model; `/context` shows what
  fills the window, so you can see what a long session is paying for.
- **In a script**: `hx -p ... --output-format json` reports `total_cost_usd`
  and `cost_known` in its one result object.
- **A limit**: `--max-budget-usd 0.50` stops the run when the next call would
  cross it. A model hx has no price for cannot be given a limit; hx says so
  rather than running without one.
- **The model**: `/model NAME` shows the new model's price before it switches.

<!-- run script=fix-add -->
```bash
printf 'def add(a, b):\n    return a - b\n' > calc.py
printf 'from calc import add\nassert add(2, 3) == 5\nprint("ok")\n' > test_calc.py
hx -p "fix calc.py" --permission-mode acceptEdits --output-format json | python3 -c "import json,sys; r=json.load(sys.stdin); print('cost', r['total_cost_usd'], 'known', r['cost_known'])"
```
<!-- expect: known True -->
