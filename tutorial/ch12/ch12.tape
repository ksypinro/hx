# Chapter 12: how hx improves itself.
#
#   brew install vhs        # once
#   vhs tutorial/ch12/ch12.tape        # from the hx checkout's root
#
# Renders tutorial/ch12/out/ch12.mp4 (and a GIF). Free and offline: no model is
# called. Scenes line up with narration.md; re-render whenever the code moves.

Output tutorial/ch12/out/ch12.mp4
Output tutorial/ch12/out/ch12.gif

Set Shell zsh
Set FontSize 17
Set Width 1600
Set Height 1000
Set Padding 28
Set Theme "Catppuccin Mocha"
Set TypingSpeed 35ms
Set CursorBlink false

Hide
Type "cd $(git rev-parse --show-toplevel) && setopt interactivecomments && export LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 GIT_PAGER=cat && alias hx=./hx && PROMPT='%F{cyan}❯%f ' && clear"
Enter
Sleep 1s
Show

# Scene 1 -- the problem: a test run refused because it was piped into tail
Type "# Before: a Gym session from before hx evolved"
Sleep 1.5s
Enter
Type "hx trace show tutorial/ch12/traces/before.jsonl --turn 7"
Sleep 800ms
Enter
Sleep 9s

# Scene 2 -- one round of the loop, replayed
Type "clear"
Enter
Type "# One round of the evolution loop: round 2, replayed"
Sleep 1.5s
Enter
Type ".venv/bin/python tutorial/ch12/replay_round.py --pace 1.2"
Sleep 800ms
Enter
Sleep 44s

# Scene 3 -- the result: the same habit, rewritten instead of refused
Type "clear"
Enter
Type "# After: the same task, with the rule in place"
Sleep 1.5s
Enter
Type "hx trace show tutorial/ch12/traces/after.jsonl --turn 9 --full | head -13"
Sleep 800ms
Enter
Sleep 10s

# Scene 4 -- every edit is a commit you can read and revert
Type "clear"
Enter
Type "git log --oneline --grep='^evolve' --grep='^review: round' --grep='^M10'"
Sleep 800ms
Enter
Sleep 7s
