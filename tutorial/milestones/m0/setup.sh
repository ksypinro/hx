# The M0 episode's extras, copied beside M0's own files by lib/prepare.sh.
#   tutorial/play.py         main.py with the model swapped for recorded moves
#   tutorial/g1_moves.jsonl  those moves: the G1 session M1 committed as its
#                            replay fixture (Claude Sonnet 4.5, via OpenRouter)
mkdir -p "$D/tutorial"
cp "$HXROOT/tutorial/milestones/m0/play.py" "$D/tutorial/"
git -C "$HXROOT" show m1:evals/fixtures/g1_session.jsonl > "$D/tutorial/g1_moves.jsonl"
