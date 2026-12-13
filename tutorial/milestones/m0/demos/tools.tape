Output tutorial/milestones/m0/demos/out/tools.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 2: run_bash on G1's workspace, directly. The asyncio REPL allows a bare await.
Type "python3 -m asyncio" Enter
Sleep 1.5s
Type "from pathlib import Path; from core import tools" Enter
Sleep 500ms
Type `ws = Path("gym/g1_single/workspace")` Enter
Sleep 500ms
Type `print(await tools.run("run_bash", {"cmd": "cat calc.py"}, ws))` Enter
Sleep 3s
Type `print(await tools.run("run_bash", {"cmd": "python3 -c 'import calc; print(calc.running_total([1, 2, 3]))'"}, ws))` Enter
Sleep 3s
Type `print(await tools.run("run_bash", {"cmd": "cat nope.py"}, ws))` Enter
Sleep 3s
Type `out = await tools.run("run_bash", {"cmd": "seq 100000"}, ws)` Enter
Sleep 800ms
Type "len(out)" Enter
Sleep 1.2s
Type `[line for line in out.splitlines() if "truncated" in line]` Enter
Sleep 4s
