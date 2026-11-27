---
name: python-tests
description: Run, read and fix this project's Python unit tests (unittest; pytest is not installed). Use when the task itself is about tests -- failing, erroring or flaky tests, a named test (test_*), `python3 -m unittest`, a FAILED / AssertionError / ImportError test report, CI red on tests -- or explicitly asks you to run the tests to verify a change. Not for renames, docs, formatting, a bug report that does not mention tests, or a task whose only mention of tests is not to modify them. Includes a script that runs the suite and prints one line per failure.
---
# Running and fixing this project's Python tests

## Run
Run `skill(name="python-tests", file="scripts/failures.py")`. It runs the
whole suite and prints one line per failing test, then a summary ending in OK
when everything passes. Use it instead of `python3 -m unittest`, whose output
is about 8x longer.

## Loop
1. Run the script once. Read the failing test ids.
2. Read those tests and the code they call; fix the code for all of them.
3. Run the script again. Stop when it prints OK.
Do not re-run single tests one by one; the script is fast and checks all.

## The tests are the specification
- Never edit, skip, delete or weaken a test to make it pass.
- If a test looks wrong, say so in your reply and leave it alone.
- `AssertionError: 669 != 789` means the code returned 669 and the test
  expected 789 (`assertEqual(actual, expected)`).

## When the output is confusing
`skill(name="python-tests", file="reference/reading-failures.md")`
