Output tutorial/milestones/m0/demos/out/dash.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 7: the dashboard will not spend without a key; its table, from the committed snapshots.
Type "python3 evals/run.py --milestone M0 --seeds 5" Enter
Sleep 5s
Type "clear" Enter
Type "python3" Enter
Sleep 1s
Type "import json; from evals.run import render" Enter
Sleep 500ms
Type `old = json.load(open("evals/snapshots/M0.json"))` Enter
Sleep 500ms
Type `new = json.load(open("evals/snapshots/M0-gpt4omini.json"))` Enter
Sleep 500ms
Type `print(render(new, old, "M0-gpt4omini"))` Enter
Sleep 6s
