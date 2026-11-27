"""Plane 2: the extension surface. M6 adds hooks; M7 skills and a subagent.

`rebuild()` turns a recorded extension config (session_start.extensions) back
into the Extension that produced it, from TODAY's code and skills, with no
runner: replay needs the prefix, never the behaviour. A reworded description
therefore diverges on `prefix`, exactly as an edited SYSTEM does.
"""


def rebuild(d: dict):
    from ext import skills, subagent
    if d["name"] == "skills":
        have = {s.name: s for s in skills.discover([skills.OPERATOR_DIR])}
        return skills.extension([have[x["name"]] for x in d.get("skills", [])
                                 if x["name"] in have])
    if d["name"] == "subagent":
        return subagent.extension(subagent.AGENTS[d["agent"]])
    raise ValueError(f"unknown extension {d['name']!r}")
