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
        return _skills(d, live)
    if d["name"] == "agents":
        return _agents(d, live)
    if d["name"] == "mcp":
        # M21 (X4, X10): every definition from the record. Replay: no runner,
        # so no server starts. Resume: a runner; core/session starts servers.
        from ext import mcp
        return mcp.from_record(d, live or None)
    if d["name"] == "web":
        from ext import web
        return web.extension(live=bool(live))
    if d["name"] == "background":
        from ext import background
        return background.extension(live=bool(live))
    if d["name"] == "subagent":
        spec = subagent.AGENTS[d["agent"]]
        if not live:
            return subagent.extension(spec)
        return subagent.extension(spec, workspace=live["workspace"], trace=live["trace"],
                                  model=live["model"], backend=live["backend"],
                                  operator_hooks=live["hook_specs"])
    raise ValueError(f"unknown extension {d['name']!r}")


def _skills(d: dict, live: dict):
    """M19: operator skills from today's OPERATOR_DIR (M7, unchanged); the
    user's and the project's from the RECORD in replay -- the repository may
    have changed or gone (E8) -- and from disk on resume, behind a fresh
    trust check, with any change recorded as extension_changed."""
    from pathlib import Path

    from ext import skills
    entries = list(d.get("skills") or [])
    have = {s.name: s for s in skills.discover([skills.OPERATOR_DIR])}
    chosen, gone = [], {}
    others = [x for x in entries if x.get("source") in ("user", "project")]
    disk = {}
    if live and others:
        from core import extend, trust
        ws = Path(live["workspace"])
        trusted = trust.Store().state(ws) in extend.TRUSTED
        found, _ = skills.discover_sources(extend.skill_roots(ws, trusted))
        disk = {s.name: s for s in found if s.source != "operator"}
    for x in entries:
        src = x.get("source", "operator")
        if src == "operator":
            if x["name"] in have:
                chosen.append(have[x["name"]])
            continue
        if not live:                       # replay: the prefix only, from the record
            chosen.append(skills.Skill(x["name"], x.get("description", ""), Path("/nonexistent"),
                                       "", x["sha"], source=src,
                                       model_invocable=not x.get("hidden")))
            continue
        now = disk.get(x["name"])
        if now is None or now.source != src:
            gone[x["name"]] = ("this folder is no longer trusted" if src == "project"
                               else "it was removed")
            continue
        if now.sha != x["sha"]:
            live["trace"].emit("extension_changed", kind="skill", name=x["name"], source=src,
                               was=x["sha"], now=now.sha)
        chosen.append(now)
    shadowed = d.get("shadowed")
    if not live:
        return skills.extension(chosen, entries=entries, shadowed=shadowed)
    return skills.extension(chosen, workspace=live["workspace"], trace=live["trace"],
                            backend=live["backend"], protect=live["protect"],
                            entries=entries, shadowed=shadowed, gone=gone)


def _agents(d: dict, live: dict):
    """M20: built-ins from today's code; a user's or a project's agent from
    the RECORD in replay (E8) -- only its entry is needed for the prefix -- and
    from disk on resume, behind a fresh trust check."""
    from pathlib import Path

    from ext import agents as ag
    from ext import subagent
    entries = list(d.get("agents") or [])
    mp = d.get("max_parallel") or subagent.MAX_PARALLEL
    if not live:
        defs = {}
        for x in entries:
            if x.get("source", "builtin") == "builtin" and x["name"] in ag.BUILTINS:
                defs[x["name"]] = ag.BUILTINS[x["name"]]
            else:
                defs[x["name"]] = ag.AgentDef(
                    name=x["name"], description=x.get("description", ""), system="",
                    tools=tuple(x["tools"]) if x.get("tools") is not None else None,
                    mode=x.get("mode"), model=x.get("model"),
                    max_turns=x.get("max_turns", 30), source=x.get("source", "user"),
                    sha=x.get("sha", ""), dropped=tuple(x.get("dropped") or ()))
        ext = subagent.agents_extension(defs, max_parallel=mp)
        # the recorded entries, byte for byte: the listing is rebuilt from them
        return type(ext)(name=ext.name, specs=ext.specs, wrap=None,
                         config={**ext.config, "agents": entries})
    from core import extend, trust
    ws = Path(live["workspace"])
    out = extend.Loaded()
    extend.load_agents(ws, trust.Store().state(ws) in extend.TRUSTED, out)
    names = {x["name"] for x in entries}
    defs = {k: v for k, v in out.agents.items() if k in names or v.source == "builtin"}
    ext = subagent.agents_extension(defs, live=True, max_parallel=mp)
    return type(ext)(name=ext.name, specs=ext.specs, wrap=ext.wrap,
                     config={**ext.config, "agents": entries})
