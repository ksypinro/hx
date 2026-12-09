# Claude Code hooks, unmodified

Each script here is written for Claude Code's hook protocol, the way its
documentation shows, and is copied into tests unchanged. `evals/test_hooks.py`
runs them under hx (M19, HK-2): Claude Code's tool and argument names on
stdin, exit 2 to block, `hookSpecificOutput` on stdout. None of them knows hx
exists.
