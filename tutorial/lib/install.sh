#!/bin/sh
# (Re)install hx from this checkout into the virtualenv the tapes use. Run it
# after changing hx's code. An installed hx never reads the checkout's .env,
# so no chapter can reach a real key.
set -e
cd "$(dirname "$0")/../.."
[ -x /tmp/hx-tutorial-venv/bin/python ] || .venv/bin/python -m venv /tmp/hx-tutorial-venv
/tmp/hx-tutorial-venv/bin/pip install -q --force-reinstall --no-deps .
/tmp/hx-tutorial-venv/bin/hx --version
