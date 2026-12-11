# D-Gym tasks

One directory per task: `task.json` (schema `hx.dgym.task/1`, `evals/schemas/hx.dgym.task.1.json`),
`task.txt` (the prompt, written fresh in the voice of an issue), `hidden/` (the upstream fix's
test changes, copied in only for grading) and `oracle.patch` (the fix's source diff).

No task is pinned yet. Choosing the commits means reading each candidate repository's history
(python-dotenv, bashlex, more-itertools, humanize, tabulate, packaging, wcwidth) and fetching it,
which is a download and the person's decision (walkthrough M22 section 15). Then:

    python evals/dgym.py fetch dg04-dotenv-export      # clones, pins, hashes; asks first
    python evals/dgym.py check                         # null must FAIL, oracle must PASS
    python evals/dgym.py run --arm recorded            # free regression check

`run --arm live` is never started by the build.
