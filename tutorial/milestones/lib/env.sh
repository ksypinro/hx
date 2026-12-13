# The hidden first line of every milestone demo tape (zsh, from the hx root):
#
#   source tutorial/milestones/lib/env.sh m0
#
# A clean copy of the tag in /tmp/hx-build/<tag> (lib/prepare.sh), the tutorial
# venv's Python first on PATH, no API keys anywhere, a throwaway HOME, and a
# short prompt naming the tag. The old code cannot spend money from here.
D=$(sh tutorial/milestones/lib/prepare.sh "$1")
for v in ${(k)parameters[(I)*_API_KEY]} ${(k)parameters[(I)*_TOKEN]} HX_PROVIDER HX_MODEL; do unset $v; done
rm -rf "${D:h}/home" "${D:h}/g1"
mkdir -p "${D:h}/home"
export HOME="${D:h}/home" PATH="/tmp/hx-tutorial-venv/bin:$PATH"
export PYTHONDONTWRITEBYTECODE=1 PYTHON_BASIC_REPL=1
export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 PAGER=cat GIT_PAGER=cat
setopt interactivecomments
PROMPT="%F{cyan}hx@$1 ❯%f "
cd "$D"
clear
