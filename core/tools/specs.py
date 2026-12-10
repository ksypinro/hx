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

# M12: the SHAPES are versioned, as M10 versioned the words. A shape is part of
# the prefix -- adding one parameter to bash made all six fixtures diverge on
# prefix in a scratch copy (M12 walkthrough, section 05) -- so every session
# records the version it ran with (session_start.tool_shapes) and replay
# rebuilds that version. A trace without the field ran version 1, the only one
# that existed. Never edit a published version; add the next one.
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


SHAPES_BY_VERSION = {
    1: SHAPES,                                       # M2-M11, unchanged byte for byte
    2: {**SHAPES,                                    # M12: bash takes a timeout
        'bash': {'type': 'object',
                 'properties': {'cmd': {'type': 'string'},
                                'timeout': {'type': 'integer'}},
                 'required': ['cmd']}},
}
# M20: bash may start a background task. The parameter's words live IN the
# shape, not in a component: an evolver that could rewrite them could also
# talk the model into leaving servers running, and the guard has no test for
# that. Only the CLI runs shape 3; the Gym and the evals stay on 2.
SHAPES_BY_VERSION[3] = {
    **SHAPES_BY_VERSION[2],
    'bash': {'type': 'object',
             'properties': {'cmd': {'type': 'string'},
                            'timeout': {'type': 'integer'},
                            'run_in_background': {
                                'type': 'boolean',
                                'description': (
                                    "true: start the command and return at once with a "
                                    "task id (b1, b2, ...) and its output file; you get a "
                                    "notice when it ends. For servers and watchers that "
                                    "must keep running, and builds or tests over a few "
                                    "minutes. Without it, anything the command leaves "
                                    "running is stopped when the call ends.")}},
             'required': ['cmd']}}
SHAPE_VERSION = 2                    # what a new session runs with


def build(load=None, shapes: int = SHAPE_VERSION) -> list[ToolSpec]:
    """The specs, with words from `load(tool_name) -> {"description", "parameters"}`
    on shape version `shapes`. Default: today's components and shapes. Replay
    passes the archived words and the recorded shape version (core/replay.py)."""
    load = load or (lambda name: components.json_(f"tool.{name}"))
    table = SHAPES_BY_VERSION[shapes]
    out = []
    for name in ORDER:
        words = load(name)
        params = copy.deepcopy(table[name])
        for p, d in words["parameters"].items():
            # Newer words may describe a parameter an older shape lacks.
            if p in params["properties"]:
                params["properties"][p]["description"] = d
        out.append(ToolSpec(name=name, description=words["description"], parameters=params))
    return out


SPECS = build()
READ_FILE, EDIT_FILE, WRITE_FILE, GREP, LIST_DIR, BASH = SPECS
