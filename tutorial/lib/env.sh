# The hidden first line of every chapter's tape:
#
#   source tutorial/lib/env.sh ch02        (from the hx checkout's root)
#
# A fresh demo world in /tmp/hx-demo, so no chapter shows your own home,
# sessions, settings or keys:
#   /tmp/hx-demo/shop   the demo project (tutorial/lib/shop), a git repository,
#                       plus tutorial/<chapter>/shop/ on top when it exists
#   /tmp/hx-demo/user   HOME; its .hx/ is hx's home, plus tutorial/<chapter>/home/
# and, when tutorial/<chapter>/script.json exists, the scripted model: the
# replies come from that file, so the chapter is free and the same every time.

HXROOT=$PWD
CH=$1
D="${HX_DEMO_DIR:-/tmp/hx-demo}"

rm -rf "${D:?}"
mkdir -p "$D/user/.hx"
cp -R "$HXROOT/tutorial/lib/shop" "$D/shop"
[ -d "$HXROOT/tutorial/$CH/shop" ] && cp -R "$HXROOT/tutorial/$CH/shop/." "$D/shop/"
[ -d "$HXROOT/tutorial/$CH/home" ] && cp -R "$HXROOT/tutorial/$CH/home/." "$D/user/.hx/"
find "$D/user/.hx" "$D/shop" -type f \( -name "*.json" -o -name "*.md" -o -name "*.py" -o -name "*.sh" \) -print0 | while IFS= read -r -d "" f; do
  [ -f "$f" ] && sed -i '' -e "s#@HXROOT@#$HXROOT#g" -e "s#@DEMO@#$D#g" "$f"
done

# A chapter's own preparation (copying a server in, say): tutorial/<ch>/setup.sh
[ -f "$HXROOT/tutorial/$CH/setup.sh" ] && . "$HXROOT/tutorial/$CH/setup.sh"

export GIT_AUTHOR_NAME=demo GIT_AUTHOR_EMAIL=demo@example.com
export GIT_COMMITTER_NAME=demo GIT_COMMITTER_EMAIL=demo@example.com
(cd "$D/shop" && git init -q -b main && git add -A && git commit -qm "shop: pricing and tests")

export HOME="$D/user" HX_HOME="$D/user/.hx" HX_SANDBOX=host DOCKER_HOST=unix:///var/run/docker.sock
export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 GIT_PAGER=cat PAGER=cat
unset HX_PROVIDER HX_MODEL
if [ -f "$HXROOT/tutorial/$CH/script.json" ]; then
  export HX_PROVIDER=script HX_MODEL="$HXROOT/tutorial/$CH/script.json"
fi
alias hx=/tmp/hx-tutorial-venv/bin/hx
# Between sessions, a tape switches the replies in a hidden step: `use msg`
# serves tutorial/<ch>/msg.json from then on.
use() { export HX_PROVIDER=script HX_MODEL="$HXROOT/tutorial/$CH/$1.json"; }

setopt interactivecomments
PROMPT='%F{cyan}shop ❯%f '
cd "$D/shop"
clear
