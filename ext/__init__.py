"""Plane 2: the extension surface. M6 adds hooks; M7 skills and a subagent.

`rebuild()` turns a recorded extension config (session_start.extensions) back
into the Extension that produced it, from TODAY's code and skills -- with no
runner for replay, which needs the prefix, never the behaviour, and with a
live runner for resume (M12). A reworded description
therefore diverges on `prefix`, exactly as an edited SYSTEM does.
"""


def rebuild(d: dict, live: dict | None = None):
    """Without `live`: no runner -- replay needs the prefix, never the
    behaviour. With `live` (M12, resume): the runner too, bound to the resumed
    session's workspace, trace, model, sandbox backend and hooks."""
    from ext import planning, skills, subagent
    live = live or {}
    if d["name"] == "planning":
        # M18: the tools it was opened with, today's words (section 16).
        return planning.extension(tuple(d.get("tools") or ()), live=bool(live))
    if d["name"] == "skills":
        have = {s.name: s for s in skills.discover([skills.OPERATOR_DIR])}
        chosen = [have[x["name"]] for x in d.get("skills", []) if x["name"] in have]
        if not live:
            return skills.extension(chosen)
        return skills.extension(chosen, workspace=live["workspace"], trace=live["trace"],
                                backend=live["backend"], protect=live["protect"])
    if d["name"] == "subagent":
        spec = subagent.AGENTS[d["agent"]]
        if not live:
            return subagent.extension(spec)
        return subagent.extension(spec, workspace=live["workspace"], trace=live["trace"],
                                  model=live["model"], backend=live["backend"],
                                  operator_hooks=live["hook_specs"])
    raise ValueError(f"unknown extension {d['name']!r}")
