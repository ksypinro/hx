"""The six declarations, in neutral terms; each adapter renders its own dialect.

Everything in this file is read by the model on every single call. Review it
the way you review a prompt, not the way you review a docstring: cost is per
token per turn, and vagueness here shows up as selection thrash there.

Conventions, enforced by lint.py:
  - the name says intent, not implementation  (edit_file, not apply_patch_v2)
  - the description says WHEN to use it and WHEN NOT TO, not only what it does
  - every parameter description carries a concrete example value
  - preconditions and the common mistake are stated explicitly
  - constraints live in the schema, where they can be enforced, not in prose
"""
from ..protocol import ToolSpec

READ_FILE = ToolSpec(
    name="read_file",
    description=(
        "Read a window of a text file, with absolute line numbers in a "
        "gutter. Use instead of `bash cat`: it does not flood the context, "
        "and the numbers give you something to refer to. Long files come "
        "back a window at a time; the truncation notice names the exact "
        "next call."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": 'Workspace-relative path, e.g. "store/pricing.py".',
            },
            "offset": {
                "type": "integer",
                "description": (
                    "0-based line to start from, e.g. 200 to continue after a "
                    "truncated first window. Omit to read from the top."
                ),
            },
            "limit": {
                "type": "integer",
                "description": (
                    "How many lines to return, e.g. 50 for a quick look. "
                    "Defaults to 200."
                ),
            },
        },
        "required": ["path"],
    },
)

EDIT_FILE = ToolSpec(
    name="edit_file",
    description=(
        "Replace an exact span in a file you have already read this "
        "session. Use instead of rewriting a whole file: cheaper, and it "
        "cannot damage what you did not mean to touch.\n"
        "old_text must match byte for byte and appear exactly once; if it "
        "appears more than once the call is rejected rather than guessing. "
        "Common mistake: copying the line-number gutter from read_file. "
        "Those columns are display only."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": 'Workspace-relative path, e.g. "store/pricing.py".',
            },
            "old_text": {
                "type": "string",
                "description": (
                    "Exact text to replace, copied from read_file output "
                    'without the gutter, e.g. "    return apply_coupon(x)". '
                    "Include surrounding lines if needed to make it unique."
                ),
            },
            "new_text": {
                "type": "string",
                "description": (
                    "The replacement text. Pass an empty string to delete the "
                    "span entirely."
                ),
            },
            "replace_all": {
                "type": "boolean",
                "description": (
                    "Replace every occurrence instead of requiring exactly "
                    "one, e.g. true when renaming a symbol. Defaults to false."
                ),
            },
        },
        "required": ["path", "old_text", "new_text"],
    },
)

WRITE_FILE = ToolSpec(
    name="write_file",
    description=(
        "Create a new file, or replace one entirely. Use only for files "
        "that do not exist yet, or when you truly mean to discard the whole "
        "contents. To change part of an existing file use edit_file, which "
        "cannot silently drop code you had not read."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": 'Workspace-relative path, e.g. "store/tax.py".',
            },
            "content": {
                "type": "string",
                "description": "The complete file contents to write.",
            },
        },
        "required": ["path", "content"],
    },
)

GREP = ToolSpec(
    name="grep",
    description=(
        "Search file contents for a regular expression; returns matching "
        "lines as path:line: text. Start here when a bug's cause is "
        "somewhere other than its symptom. Search a short distinctive "
        "substring, not a whole line -- long patterns miss on whitespace "
        "you cannot see."
    ),
    parameters={
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": 'Python regular expression, e.g. "def line_total".',
            },
            "path": {
                "type": "string",
                "description": (
                    'Directory to search under, e.g. "store". Defaults to the '
                    "workspace root."
                ),
            },
            "glob": {
                "type": "string",
                "description": (
                    'Filename pattern to restrict the search, e.g. "*.py". '
                    "Defaults to every file."
                ),
            },
            "ignore_case": {
                "type": "boolean",
                "description": (
                    "Match case-insensitively, e.g. true when unsure of "
                    "capitalisation. Defaults to false."
                ),
            },
        },
        "required": ["pattern"],
    },
)

LIST_DIR = ToolSpec(
    name="list_dir",
    description=(
        "List a directory, or find files by name anywhere under it with "
        "glob. Use it to orient yourself, whenever a path you expected does "
        "not exist, and to locate files -- use this rather than `bash find`. "
        "grep searches inside files; this searches for them."
    ),
    parameters={
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": (
                    'Workspace-relative directory, e.g. "store". Defaults to '
                    "the workspace root."
                ),
            },
            "glob": {
                "type": "string",
                "description": (
                    "Match filenames recursively instead of listing one "
                    'level, e.g. "test_*.py" to find test files anywhere.'
                ),
            },
        },
        "required": [],
    },
)

BASH = ToolSpec(
    name="bash",
    description=(
        "Run a bash command in the workspace; returns combined output "
        "prefixed with the exit code. The escape hatch: tests, git, and "
        "anything the other tools do not cover.\n"
        "Do NOT use it to read (read_file), edit (edit_file), search "
        "(grep), or list files (list_dir). Reaching for bash to do those "
        "is the most common way to waste a turn."
    ),
    parameters={
        "type": "object",
        "properties": {
            "cmd": {
                "type": "string",
                "description": 'The bash command to run, e.g. "python3 -m pytest -q".',
            },
        },
        "required": ["cmd"],
    },
)

SPECS = [READ_FILE, EDIT_FILE, WRITE_FILE, GREP, LIST_DIR, BASH]
