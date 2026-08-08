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
        "left-hand gutter. Prefer this over `bash cat`: it does not flood the "
        "context with a whole file, and the line numbers give you something "
        "to refer to.\n"
        "\n"
        "Large files come back one window at a time. When output is "
        "truncated the tool tells you the exact call to make next, with the "
        "offset already worked out."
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
        "Replace an exact span of text in a file you have already read in "
        "this session. Prefer this over rewriting a whole file: it is cheaper "
        "and it cannot damage the parts you did not mean to touch.\n"
        "\n"
        "old_text must match the file byte for byte, including indentation, "
        "and must appear exactly once. If it appears more than once the call "
        "is rejected rather than guessing -- add surrounding lines until the "
        "span is unique, or pass replace_all.\n"
        "\n"
        "The most common mistake is copying the line-number gutter out of "
        "read_file output. Those columns are display only; old_text must be "
        "the file's own bytes."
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
        "Create a new file, or overwrite one completely. Use this only for "
        "files that do not exist yet, or when you genuinely intend to replace "
        "the entire contents.\n"
        "\n"
        "To change part of an existing file use edit_file instead: it is "
        "cheaper and it cannot silently discard code you had not read."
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
        "Search file contents for a regular expression and return matching "
        "lines as path:line: text. This is how you find code you cannot "
        "already name -- start here when a bug's cause is somewhere other "
        "than where the symptom appears.\n"
        "\n"
        "Search for a short distinctive substring rather than a whole line; "
        "long patterns miss because of whitespace you cannot see."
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
        "List the entries of a directory, marking which are directories and "
        "giving the size of each file. Use it to orient yourself in an "
        "unfamiliar repository, and whenever a path you expected turns out "
        "not to exist."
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
        },
        "required": [],
    },
)

BASH = ToolSpec(
    name="bash",
    description=(
        "Run a bash command in the workspace and return its combined output, "
        "prefixed with the exit code. This is the escape hatch: use it for "
        "running tests, for git, and for anything the other tools do not "
        "cover.\n"
        "\n"
        "Do NOT use it to read files (use read_file, which gives line numbers "
        "and does not flood the context), to edit files (use edit_file, which "
        "cannot corrupt the parts you did not mean to touch), or to search "
        "(use grep). Reaching for bash to do those is the most common way to "
        "waste a turn."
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
