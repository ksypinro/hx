#!/bin/sh
# Render chapters: sh tutorial/render.sh            (all of them)
#                  sh tutorial/render.sh ch03 ch08  (some)
# One at a time: every chapter rebuilds the same demo folder (/tmp/hx-demo).
cd "$(dirname "$0")/.." || exit 1
[ -x /tmp/hx-tutorial-venv/bin/hx ] || sh tutorial/lib/install.sh || exit 1
[ $# -gt 0 ] || set -- ch00 ch01 ch02 ch03 ch04 ch05 ch06 ch07 ch08 ch09 ch10 ch11 ch12
status=0
for c in "$@"; do
  mkdir -p "tutorial/$c/out"
  if vhs "tutorial/$c/$c.tape" > "tutorial/$c/out/vhs.log" 2>&1; then
    echo "$c ok   tutorial/$c/out/$c.mp4"
  else
    echo "$c FAILED  (tutorial/$c/out/vhs.log)"; status=1
  fi
done
exit $status
