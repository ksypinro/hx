#!/usr/bin/env bash
# M22 (CLI-6, NFR-4; walkthrough M22 section 19): pipx install to a first
# successful task, timed, in a container that has never seen hx.
#
# EVERYTHING HERE DOWNLOADS (pipx, hx's dependencies from PyPI, the model's
# answers) and the first task costs a few cents: it is yours to run. Build the
# wheel first (python evals/release.py), then:
#
#   docker run --rm -it -e OPENROUTER_API_KEY -v "$PWD/dist:/dist:ro" \
#       -v "$PWD/evals/fresh_machine.sh:/fresh_machine.sh:ro" \
#       python:3.12-slim bash /fresh_machine.sh
#
# Optional second part, the free suite on Linux (NFR-4's Linux half; expect
# failures, each one fixed or written into the audit as a Linux limitation):
#
#   docker run --rm -it -v "$PWD:/hx:ro" -v "$PWD/evals/fresh_machine.sh:/fresh_machine.sh:ro" \
#       python:3.12-slim bash /fresh_machine.sh --suite
#
#   bash evals/fresh_machine.sh --dry-run [--suite]   prints each command; runs and downloads nothing
#
# The key arrives as an environment variable for this run only. It is written
# to ~/.hx/.env with mode 600 -- the documented path -- and never printed.
set -euo pipefail
DRY=0; SUITE=0
for a in "$@"; do
  case "$a" in --dry-run) DRY=1 ;; --suite) SUITE=1 ;; *) echo "unknown argument: $a" >&2; exit 2 ;; esac
done

now() { python3 -c 'import time; print(time.time())'; }
T0=$(now)
t() { [ "$DRY" = 1 ] || python3 -c 'import sys; print(f"{sys.argv[1]:<22} {float(sys.argv[2]) - float(sys.argv[3]):6.1f}s")' "$1" "$(now)" "$T0"; }
run() {                       # run CMD... ; in a dry run print it instead
  if [ "$DRY" = 1 ]; then printf '+ %s\n' "$*"; else eval "$*"; fi
}
ok_to_fail() { if [ "$DRY" = 1 ]; then printf '+ %s   # expected to fail: no key yet\n' "$*"; else eval "$*" || true; fi; }

if [ "$SUITE" = 1 ]; then
  run 'mkdir /work-hx && cd /hx && tar --exclude=.venv --exclude=traces -cf - . | tar -xf - -C /work-hx && cd /work-hx'
  run 'python -m venv /venv && . /venv/bin/activate'      # never the checkout's macOS .venv
  run 'pip install --quiet -e .'
  run 'python evals/suite.py --label linux'
  t "free suite (Linux)"
  exit 0
fi

run 'python -m pip install --user --quiet pipx && export PATH="$HOME/.local/bin:$PATH"'; t "pipx installed"
run 'pipx install --quiet /dist/hx_agent-*-py3-none-any.whl';                             t "hx installed"
ok_to_fail 'hx doctor';                                                                   t "doctor (no key)"
run 'mkdir -p ~/.hx && printf "OPENROUTER_API_KEY=%s\n" "$OPENROUTER_API_KEY" > ~/.hx/.env && chmod 600 ~/.hx/.env'
run 'hx doctor';                                                                          t "doctor (key set)"
run 'mkdir -p /work/demo && cd /work/demo'      # the image has no git, and the task needs none
run "printf 'def add(a, b):\\n    return a - b\\n' > calc.py"
run "printf 'from calc import add\\nassert add(2, 3) == 5\\nprint(\"ok\")\\n' > test_calc.py"
run 'hx -p "test_calc.py fails; fix calc.py so it passes" --permission-mode acceptEdits'; t "first task"
run 'python test_calc.py';                                                                t "verified"
