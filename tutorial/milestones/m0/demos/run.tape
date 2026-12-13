Output tutorial/milestones/m0/demos/out/run.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 5: the free run. A scratch copy of G1, the recorded moves, real tools; then the grader.
Type "cp -R gym/g1_single/workspace /tmp/hx-build/g1" Enter
Sleep 600ms
Type "python3 tutorial/play.py --task gym/g1_single/task.txt --workspace /tmp/hx-build/g1" Enter
Sleep 4s
Type "(cd /tmp/hx-build/g1 && bash /tmp/hx-build/m0/gym/g1_single/test.sh)" Enter
Sleep 2.5s
Type `jq -r 'select(.type == "tool_call_start") | .args.cmd | split("\n")[0]' traces/*.jsonl` Enter
Sleep 5s
