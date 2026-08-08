# Archived fixtures

Recordings the replay gate no longer runs, kept because they are executable
records of how the harness used to behave.

`g1_session-m1-bash-only.jsonl` — recorded by 10ca52f (M1), when the harness
had exactly one tool, `run_bash`. It cannot replay against M2 or later: the
tool set is part of the hashed context prefix, so it diverges at turn 1 by
construction, and the calls it records are to a tool that no longer exists.

It is kept rather than deleted because M10's evidence corpus will want the
contrast between a one-tool harness and a real ACI, and that contrast cannot
be reconstructed from prose. Files in this directory are excluded from the
gate (which globs `evals/fixtures/*.jsonl`, not this subdirectory) — they are
out of the test suite, not out of the repository.
