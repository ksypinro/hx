# Reading unittest output

## FAIL vs ERROR
- `FAIL`: an assertion was false. The code ran and returned the wrong value.
- `ERROR`: an exception escaped the test. Read the last frame of the
  traceback that is inside this project (not inside the standard library);
  that is where the exception came from.
- `FAILED (failures=2, errors=1)`: three different tests, not three symptoms
  of one. Fix errors first; they often hide failures behind them.

## Import errors
- `unittest.loader._FailedTest` / `ModuleNotFoundError: No module named 'x'`:
  check that you ran from the workspace root, that every package directory
  has an `__init__.py`, and that the import names the package
  (`from shipping import ...`), not a file path.

## Flaky tests
Run the one test several times:
`for i in 1 2 3 4 5; do python3 -m unittest tests.test_x.T.test_y 2>&1 | tail -1; done`
Then look for: the current time or date; random numbers without a seed;
iteration over a set; files or globals left behind by an earlier test;
floating-point equality (`assertAlmostEqual`, not `assertEqual`).

## Passes alone, fails in the suite
Shared state between tests: a module-level cache, a class attribute mutated
by one test, an environment variable. `setUp` must rebuild what a test needs.

## Assertion messages
- `assertEqual(a, b)`: `a != b`; in this project `a` is the actual value.
- `assertTrue(x)`: `False is not true`. Add a message argument or switch to a
  specific assertion to see the value.
- `assertRaises`: `ValueError not raised` means the code accepted input it
  should have rejected.
