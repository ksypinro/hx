Output tutorial/milestones/m0/demos/out/loop.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 4: what the loop imports (no provider), then M0's smoke tests: free, no key.
Type `grep -nE "^(from|import) " core/loop.py` Enter
Sleep 3s
Type `grep -ciE "openai|anthropic|openrouter" core/loop.py` Enter
Sleep 3.5s
Type "python3 evals/test_smoke.py" Enter
Sleep 5s
