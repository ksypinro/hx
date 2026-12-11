"""Everything the harness reads from the environment, in one place.

Secrets and model choice live in .env -- never in code, never in git. The
provider and model id are configuration rather than constants because
swapping them is the cheapest experiment in the pilot, and from M10 it is
something the harness may want to vary on its own.
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent


def env_files() -> list[Path]:
    """M22 (CLI-6): where a key may live, strongest first after the environment,
    which always wins (load_dotenv never overrides a variable already set):
    ~/.hx/.env, the home an installed hx has; then the checkout's .env, only
    when hx runs from its checkout. An install never looks inside site-packages."""
    from .buildinfo import is_checkout
    home = Path(os.environ.get("HX_HOME") or Path.home() / ".hx")
    return [home / ".env"] + ([ROOT / ".env"] if is_checkout() else [])


for _f in env_files():
    load_dotenv(_f)

PROVIDER = os.getenv("HX_PROVIDER", "openrouter").strip().lower()
# M22: the built-in default is a model core/models.json knows -- tool calling
# verified, prices fitted -- so a fresh install's first /cost is a number, not
# "unknown". Until M22 it was a model hx had never been measured with; the
# author never saw it, because the checkout's .env sets HX_MODEL. Change it
# with `hx config set model ...` or HX_MODEL.
DEFAULT_MODEL = "deepseek/deepseek-v4-flash"
MODEL = os.getenv("HX_MODEL", DEFAULT_MODEL)
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL",
                                "https://openrouter.ai/api/v1")
APP_TITLE = os.getenv("HX_APP_TITLE", "hx-harness-pilot")
APP_URL = os.getenv("HX_APP_URL", "https://github.com/local/hx")

_KEY_VAR = {
    "openrouter": "OPENROUTER_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}
_KEY_URL = {
    "openrouter": "https://openrouter.ai/keys",
    "openai": "https://platform.openai.com/api-keys",
    "anthropic": "https://console.anthropic.com/settings/keys",
}


def require_key(provider: str) -> str:
    """Fail with the fix, not just the fault."""
    var = _KEY_VAR.get(provider)
    if var is None:
        raise SystemExit(
            f"HX_PROVIDER={provider!r} is not one of: "
            + ", ".join(sorted(_KEY_VAR))
        )
    key = os.getenv(var, "")
    if not key:
        home = env_files()[0]
        raise SystemExit(
            f"{var} is not set (HX_PROVIDER={provider}).\n"
            f"  Get a key at {_KEY_URL[provider]}, then either\n"
            f"    export {var}=...\n"
            f"  or put the line {var}=... in {home} and run: chmod 600 {home}\n"
            "  (looked in the environment, then " + ", then ".join(map(str, env_files())) + ")\n"
            "  hx doctor checks this and everything else a session needs."
        )
    return key

# Which sandbox backend the default tool stack uses. `host` is the default
# because Docker is not everywhere and a hard dependency would stop the smoke
# test running offline; `docker` is the only backend with real network
# isolation and a pids limit that holds. The security suites run BOTH and
# report per backend, because a row that says 20/20 without naming the
# backend is a number that gets quoted without its caveat.
SANDBOX = os.getenv("HX_SANDBOX", "host").strip().lower()

# Pin OpenRouter to one upstream provider (e.g. "Wafer"). Implicit caches
# (Gemma, DeepSeek) live on whichever provider served the previous turn, and
# default routing moved conversations between providers mid-session and
# missed. Pinning buys cache hits and costs failover: an outage fails the
# call instead of rerouting. Empty means "let OpenRouter route". Recorded in
# every snapshot, because a pinned and an unpinned run are different
# experiments.
ROUTE_PROVIDER = os.getenv("HX_ROUTE_PROVIDER", "").strip()

# Deliberately breaks the cache: a fresh timestamp ahead of the system prompt
# on every turn. Skips the prefix lint and the replay gate, and stamps the
# snapshot so the run can never be mistaken for a real one. For the M4
# experiment only.
UNSAFE_PREFIX_EXPERIMENT = os.getenv("HX_UNSAFE_PREFIX_EXPERIMENT", "") == "1"

# M11. Rounds per exchange for an interactive session (`hx chat`). The Gym
# keeps loop.MAX_TURNS = 25, recorded in every fixture; 96 of 2,176 finished
# recorded sessions stopped there. A conversation gets room, and the existing
# breakers (truncation, stop rejections, budget refusals) stay.
MAX_ROUNDS = int(os.getenv("HX_MAX_ROUNDS") or "200")   # empty = unset, as the env layer reads it

# M5. The harness's context budget, in tokens -- configuration, not the
# model's window. 131,072 is 12.5% of DeepSeek's 1M window, under Sonnet's
# 200k price tier and Gemma's 262k window, and never binds on G1/G2 by
# design. A task can override it in task.json (G4 does). Recorded in
# session_start, and replay always uses the recorded value.
CONTEXT_BUDGET = int(os.getenv("HX_CONTEXT_BUDGET") or "131072")   # empty = unset, as the env layer reads it

# M5. The model's output allowance per call. 4,096 was M0's number and
# reasoning models outgrew it: on G4's oracle arm (no budget, ~34k-token
# context) DeepSeek V4.1 Flash spent all 4,096 tokens reasoning and returned
# nothing on 11 turns across the three seeds measured -- while under the
# 24k budget it did so once in 1,695 turns. Recorded in session_start and the
# snapshot: an output cap is part of the configuration a number was measured
# under.
MAX_TOKENS = int(os.getenv("HX_MAX_TOKENS") or "16384")   # empty = unset, as the env layer reads it
