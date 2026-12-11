"""M2 -- enforce the conventions in specs.py. Cheap, and it fails loudly in CI.

Every rule here encodes a mistake that is invisible at review time and
expensive at run time. Conventions that are not enforced decay, and this file
decays invisibly because nothing breaks when it does.
"""
from __future__ import annotations

import re

BANNED = re.compile(r"\b(v\d+|impl|helper|util|utils|wrapper|handler)\b", re.I)
MIN_DESCRIPTION = 120
MIN_PARAM_DESCRIPTION = 20
# Free-form payloads: an "e.g." for the entire contents of a file would be
# noise, and noise in prompt text is not free.
EXAMPLE_EXEMPT = {"new_text", "content"}


def lint(specs) -> list[str]:
    problems: list[str] = []
    names = [s.name for s in specs]

    for s in specs:
        at = f"{s.name}: "
        if not re.fullmatch(r"[a-z]+(_[a-z]+)*", s.name):
            problems.append(at + "name must be snake_case")
        if BANNED.search(s.name):
            problems.append(at + "name describes implementation, not intent")
        if len(s.description) < MIN_DESCRIPTION:
            problems.append(
                at + f"description is {len(s.description)} chars, under "
                f"{MIN_DESCRIPTION} -- it is prompt text, spend the tokens")

        props = s.parameters.get("properties", {})
        required = s.parameters.get("required", [])
        if not isinstance(props, dict):
            problems.append(at + "properties must be an object")
            continue

        for pname, p in props.items():
            d = p.get("description", "")
            if not d:
                problems.append(at + f"parameter {pname!r} has no description")
                continue
            if len(d) < MIN_PARAM_DESCRIPTION:
                problems.append(at + f"parameter {pname!r}: description too thin")
            if "type" not in p:
                problems.append(at + f"parameter {pname!r} has no type")
            if pname not in EXAMPLE_EXEMPT and "e.g." not in d:
                problems.append(
                    at + f"parameter {pname!r}: give a concrete example value")

        for req in required:
            if req not in props:
                problems.append(at + f"required param {req!r} is not declared")

    if len(names) != len(set(names)):
        problems.append("duplicate tool names -- guaranteed selection thrash")
    return problems
