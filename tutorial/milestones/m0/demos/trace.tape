Output tutorial/milestones/m0/demos/out/trace.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 1: a trace by hand. emit() returns the record; the file holds one line per event.
Type "python3" Enter
Sleep 1.2s
Type "from core.trace import Trace" Enter
Sleep 500ms
Type "t = Trace()" Enter
Sleep 500ms
Type `t.emit("session_start", task="fix calc.py")` Enter
Sleep 2.5s
Type `t.emit("session_end", stop_reason="end_turn", turns=1)` Enter
Sleep 3s
Type "exit()" Enter
Sleep 600ms
Type "ls traces/" Enter
Sleep 1.5s
Type "cat traces/*.jsonl" Enter
Sleep 5s
