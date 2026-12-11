"""M12/M13 -- the subset of JSON Schema hx uses, without a dependency.

Moved here from evals/schemas/validate.py at M13: settings files are
validated at run time (core/settings.py), and the core may not import the
test tree. evals/schemas/validate.py re-exports this module unchanged.

type (a name or a list of names), enum, required, properties,
additionalProperties (true, false or a schema), items. That is all the
committed schemas use; they stay standard JSON Schema, so a consumer in any
language can validate with a real library (NFR-5: no undeclared dependency).

Book: 1.8 (the observability plane: shapes that are checked).
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "evals" / "schemas"
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool,
         "null": type(None), "integer": int, "number": (int, float)}


class Invalid(ValueError):
    pass


def _is(v, name: str) -> bool:
    if name in ("integer", "number") and isinstance(v, bool):
        return False                       # JSON's true is not a number
    return isinstance(v, TYPES[name])


def validate(v, schema: dict, at: str = "$") -> None:
    """Raise Invalid, naming the path, at the first value that does not fit."""
    names = schema.get("type")
    if names is not None:
        names = [names] if isinstance(names, str) else names
        if not any(_is(v, n) for n in names):
            raise Invalid(f"{at}: {v!r} is not {' or '.join(names)}")
    if "enum" in schema and v not in schema["enum"]:
        raise Invalid(f"{at}: {v!r} is not one of {schema['enum']}")
    if isinstance(v, dict):
        for k in schema.get("required", ()):
            if k not in v:
                raise Invalid(f"{at}: missing {k!r}")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for k, x in v.items():
            if k in props:
                validate(x, props[k], f"{at}.{k}")
            elif extra is False:
                raise Invalid(f"{at}: unexpected {k!r}")
            elif isinstance(extra, dict):
                validate(x, extra, f"{at}.{k}")
    if isinstance(v, list) and "items" in schema:
        for i, x in enumerate(v):
            validate(x, schema["items"], f"{at}[{i}]")


def load(name: str) -> dict:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def check(schema: dict, value) -> tuple[str, str] | None:
    """(where, why) of the first violation, or None. `where` is a dotted key
    path without the leading `$.` -- what a settings error names."""
    try:
        validate(value, schema)
    except Invalid as exc:
        where, _, why = str(exc).partition(": ")
        return where.removeprefix("$").lstrip("."), why
    return None
