# Chapter 11: scripting with print mode (narration)

About 1½ minutes.

## Scene 1: one task, no interface
*`hx -p "Fix the coupon bug" --permission-mode acceptEdits; echo "exit $?"`.*
> `-p` runs one task and prints the answer: no interface, ready for scripts.
> The exit code says whether it succeeded.

## Scene 2: pipes
*`git diff | hx -p "Write a one-line commit message..."`.*
> Standard input becomes part of the prompt, so hx fits in a pipeline.

## Scene 3: machine-readable output
*`--output-format json | jq`; `--output-format stream-json | jq -c '{type}'`.*
> `--output-format json` returns one object: the result, the cost, the turns.
> `stream-json` emits every event as it happens, one per line.

## Scene 4: in CI, nothing waits for a person
*`--permission-mode dontAsk`; the denied edit.*
> With no one there to approve, `dontAsk` refuses anything that would have
> asked, and the JSON lists each refusal with the rule behind it. The edit was
> refused here, so a CI job would allow edits with a rule, or `acceptEdits`.
