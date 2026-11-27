"""Run the unittest suite and print ONE line per failing test.

Level 4 of a skill: executed, never read -- its source never enters the
model's context, only this output does.
"""
import io
import sys
import unittest

suite = unittest.defaultTestLoader.discover(sys.argv[1] if len(sys.argv) > 1 else ".")
stream = io.StringIO()
result = unittest.TextTestRunner(stream=stream, verbosity=0).run(suite)
for kind, items in (("FAIL", result.failures), ("ERROR", result.errors)):
    for test, tb in items:
        last = [l for l in tb.strip().splitlines() if l.strip()][-1].strip()
        print(f"{kind}  {test.id()}  --  {last[:160]}")
print(f"{result.testsRun} run, {len(result.failures)} failed, {len(result.errors)} errors"
      + ("  OK" if result.wasSuccessful() else ""))
sys.exit(0 if result.wasSuccessful() else 1)
