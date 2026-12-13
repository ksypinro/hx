Output tutorial/milestones/m0/demos/out/gym.mp4
Source tutorial/lib/settings.tape
Set Height 880

Hide
Type "source tutorial/milestones/lib/env.sh m0" Enter
Sleep 2s
Show
Sleep 600ms

# Part 6: the task, the grader on the untouched code, and the dashboard's grader check.
Type "ls gym/g1_single" Enter
Sleep 1.5s
Type "cat gym/g1_single/task.txt" Enter
Sleep 4.5s
Type "(cd gym/g1_single/workspace && bash ../test.sh)" Enter
Sleep 3.5s
Type `python3 -c "import pathlib, evals.run as r; print(r.check_verifier(pathlib.Path('gym/g1_single').resolve()))"` Enter
Sleep 4.5s
