"""M2 tool layer: five purpose-built tools plus one policed escape hatch.

M0 gave the agent a terminal. This gives it an interface -- read_file,
edit_file, write_file, grep, list_dir -- with bash kept for tests, git, and
anything unforeseen. The point is not that bash disappears; it is that bash
stops being the first thing reached for, which is the precondition for
gating it at M3.

Most of the effort in this package is in the error messages. A tool error
that names the fix converts a wasted turn into a recovery, and
evals/test_error_recovery.py measures whether that is actually true here.
"""
from .layer import TIMEOUT_S, TRUNCATION_MARK, ToolLayer
from .lint import lint
from .result import ToolResult
from .specs import SPECS

__all__ = ["SPECS", "ToolLayer", "ToolResult", "lint", "TIMEOUT_S",
           "TRUNCATION_MARK"]
