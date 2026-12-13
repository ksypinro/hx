Output tutorial/milestones/m0/demos/out/model.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 3: the factory, with no key set. It fails with the fix, not just the fault.
Type `python3 -c "from core.model import build; build('openrouter', 'anthropic/claude-sonnet-4.5')"` Enter
Sleep 5s
Type `python3 -c "from core.model import build; build('anthropic', 'claude-sonnet-4-5')"` Enter
Sleep 5s
