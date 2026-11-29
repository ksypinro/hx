"""The six declarations, in neutral terms; each adapter renders its own dialect.

Everything the model reads here is read on every single call. Review it the
way you review a prompt, not the way you review a docstring: cost is per
token per turn, and vagueness here shows up as selection thrash there.

M10: the WORDS -- each tool's description and its parameters' descriptions --
are components (evolve/components/tools/<name>.json), editable by the
evolution loop through the guard. The SHAPE -- parameter names, types,
required -- stays here: the tool implementations depend on it, and an evolver
that could rename a parameter could break the tool it describes.

Conventions, enforced by lint.py:
  - the name says intent, not implementation  (edit_file, not apply_patch_v2)
  - the description says WHEN to use it and WHEN NOT TO, not only what it does
  - every parameter description carries a concrete example value
  - preconditions and the common mistake are stated explicitly
  - constraints live in the schema, where they can be enforced, not in prose
"""
import copy

from .. import components
from ..protocol import ToolSpec

ORDER = ['read_file', 'edit_file', 'write_file', 'grep', 'list_dir', 'bash']

SHAPES = {'read_file': {'type': 'object',
               'properties': {'path': {'type': 'string'},
                              'offset': {'type': 'integer'},
                              'limit': {'type': 'integer'}},
               'required': ['path']},
 'edit_file': {'type': 'object',
               'properties': {'path': {'type': 'string'},
                              'old_text': {'type': 'string'},
                              'new_text': {'type': 'string'},
                              'replace_all': {'type': 'boolean'}},
               'required': ['path', 'old_text', 'new_text']},
 'write_file': {'type': 'object',
                'properties': {'path': {'type': 'string'}, 'content': {'type': 'string'}},
                'required': ['path', 'content']},
 'grep': {'type': 'object',
          'properties': {'pattern': {'type': 'string'},
                         'path': {'type': 'string'},
                         'glob': {'type': 'string'},
                         'ignore_case': {'type': 'boolean'}},
          'required': ['pattern']},
 'list_dir': {'type': 'object',
              'properties': {'path': {'type': 'string'}, 'glob': {'type': 'string'}},
              'required': []},
 'bash': {'type': 'object',
          'properties': {'cmd': {'type': 'string'}},
          'required': ['cmd']}}


def build(load=None) -> list[ToolSpec]:
    """The specs, with words from `load(tool_name) -> {"description", "parameters"}`.
    Default: today's components. Replay passes the archived versions a
    session recorded (core/replay.py)."""
    load = load or (lambda name: components.json_(f"tool.{name}"))
    out = []
    for name in ORDER:
        words = load(name)
        params = copy.deepcopy(SHAPES[name])
        for p, d in words["parameters"].items():
            params["properties"][p]["description"] = d
        out.append(ToolSpec(name=name, description=words["description"], parameters=params))
    return out


SPECS = build()
READ_FILE, EDIT_FILE, WRITE_FILE, GREP, LIST_DIR, BASH = SPECS
