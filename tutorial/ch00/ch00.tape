# Introduction: hx in one minute. vhs tutorial/ch00/ch00.tape (from the hx root)
Output tutorial/ch00/out/ch00.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch00"
Enter
Sleep 2s
Show

Type "# hx: a coding agent for your terminal"
Sleep 1s
Enter
Type "python3 -m unittest 2>&1 | tail -1"
Enter
Sleep 2.5s
Type `hx "The coupon tests fail. Find out why and fix it." --permission-mode acceptEdits`
Sleep 700ms
Enter
Sleep 11s
Screenshot tutorial/ch00/out/s1.png
Type "/cost"
Enter
Sleep 5s
Screenshot tutorial/ch00/out/s2.png
Ctrl+D
Sleep 1.5s
Type "clear"
Enter
Type "# every session is a file you can list, resume, fork and replay"
Sleep 1s
Enter
Type "hx sessions"
Enter
Sleep 4s
Type "git diff --stat"
Enter
Sleep 4s
Screenshot tutorial/ch00/out/s3.png
