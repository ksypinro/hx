#!/bin/sh
# Record an episode's terminal demos with VHS (from the hx checkout's root):
#
#   sh tutorial/milestones/lib/record.sh m0            # every tape
#   sh tutorial/milestones/lib/record.sh m0 tools      # one tape
#
# Needs vhs, and the tutorial venv (sh tutorial/lib/install.sh).
set -eu
EP=$1; shift
DIR=tutorial/milestones/$EP/demos
mkdir -p "$DIR/out"
if [ $# -eq 0 ]; then set -- $(cd "$DIR" && ls *.tape | sed 's/\.tape$//'); fi
for t in "$@"; do
  echo "recording $t"
  vhs "$DIR/$t.tape" >/dev/null
done
