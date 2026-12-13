#!/bin/sh
# Unpack one milestone tag into a clean folder and print the folder's path.
#
#   sh tutorial/milestones/lib/prepare.sh m0        (from the hx checkout's root)
#
# The folder is $HX_BUILD_DIR/<tag>, /tmp/hx-build/m0 by default: the tag's
# tracked files and nothing else. `git archive` leaves out .env, so no key is
# in reach of the old code. An episode's extras (its setup.sh) go beside the
# tag's files, in a tutorial/ folder, never over them.
set -eu
TAG=$1
HXROOT=$(pwd)
B=${HX_BUILD_DIR:-/tmp/hx-build}
D=$B/$TAG
rm -rf "$D"
mkdir -p "$D"
git -C "$HXROOT" archive "$TAG" | tar -x -C "$D"
S=$HXROOT/tutorial/milestones/$TAG/setup.sh
if [ -f "$S" ]; then HXROOT=$HXROOT D=$D sh "$S"; fi
echo "$D"
