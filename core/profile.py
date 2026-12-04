"""M12 -- one configuration for every front end (spec principle PR-1).

Through M10 the Gym ran the FULL harness -- operator hooks (M10's accepted
tail rewrite among them) and operator skills -- while `hx run` and `hx chat`
ran none of it: two harnesses under one name. `hx -p`, `hx chat` and M15's
prompt now all ask this module, and the Gym's Arm uses the same sources.

--bare is the same profile with every CUSTOMISATION removed: operator hooks,
skills, HX.md. Security is not a customisation: the boundary nonce, taint, the
policy gate, the sandbox and egress default-deny stay on in a bare session.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import components, config, egress


@dataclass(frozen=True)
class Profile:
    bare: bool = False
    max_turns: int = config.MAX_ROUNDS          # 200: a conversation, not a Gym task
    max_cost_usd: float | None = None
    system_append: str = ""

    @property
    def name(self) -> str:
        return "bare" if self.bare else "full"


def session_kwargs(p: Profile, workspace: Path, trace, model) -> dict:
    """Session.open keyword arguments for this profile in this workspace."""
    kw = dict(max_turns=p.max_turns, max_cost_usd=p.max_cost_usd,
              system_append=p.system_append, profile=p.name)
    if p.bare:
        return {**kw, "project_memory": "", "hook_specs": (), "extensions": ()}
    from ext import skills as ext_skills
    from ext.hooks import load as load_hooks
    # Operator configuration only, never the workspace's (M6, M9): the same
    # file evals/run.py's Arm.hooks_for reads, with no task config.
    specs = load_hooks(components.root() / "hooks" / "operator.json", {}, {})
    found = ext_skills.discover([ext_skills.OPERATOR_DIR])
    exts = ((ext_skills.extension(found, workspace=workspace, trace=trace,
                                  backend=config.SANDBOX,
                                  protect=egress.protected_from(specs)),)
            if found else ())
    # HX.md: Session.open loads it when project_memory is None (M4). The
    # search subagent stays off: the Gym enables it per task, and M20 replaces
    # it with a general agent tool.
    return {**kw, "hook_specs": specs, "extensions": exts}
