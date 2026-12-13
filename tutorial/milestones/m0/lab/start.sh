#!/bin/sh
# Make the M0 lab's starting folder. Run it from your hx checkout:
#
#   sh tutorial/milestones/m0/lab/start.sh ~/hx-m0
#
# You get what M0 did not have to invent: the task, the buggy file, M0's own
# smoke tests, the two committed snapshots, a recorded model session, and the
# checker. Every file you will write is missing. See ../lab.md.
set -eu
DEST=${1:?usage: sh tutorial/milestones/m0/lab/start.sh <new folder>}
HXROOT=$(git rev-parse --show-toplevel)
if [ -n "$(ls -A "$DEST" 2>/dev/null)" ]; then
  echo "$DEST already exists and is not empty; pick a new folder." >&2
  exit 1
fi
mkdir -p "$DEST/lab"
git -C "$HXROOT" archive m0 \
  .gitignore .env.example requirements.txt \
  core/__init__.py evals/__init__.py traces/.gitkeep \
  evals/test_smoke.py evals/snapshots \
  gym/g1_single/task.txt gym/g1_single/workspace \
  | tar -x -C "$DEST"
git -C "$HXROOT" show m1:evals/fixtures/g1_session.jsonl > "$DEST/lab/g1_moves.jsonl"
cp "$HXROOT/tutorial/milestones/m0/lab/check.py" "$DEST/lab/check.py"
echo "M0 lab ready in $DEST"
echo "next:  cd $DEST && python3 lab/check.py 1"
