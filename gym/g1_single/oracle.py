"""The known-good fix.

The eval runner applies this to a pristine copy to prove test.sh CAN pass. A
grader nobody has proved can pass is not a grader, it is a hope.
"""
from pathlib import Path

FIXED = '''def running_total(nums):
    """Return a list where element i is the sum of nums[0] through nums[i].

    running_total([1, 2, 3]) -> [1, 3, 6]
    """
    out = []
    total = 0
    for n in nums:
        total += n
        out.append(total)
    return out
'''


def apply(workspace: Path) -> None:
    (workspace / "calc.py").write_text(FIXED, encoding="utf-8")
