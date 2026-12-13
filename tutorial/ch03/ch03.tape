# Chapter 3: safety -- the gate, rules and the sandbox. vhs tutorial/ch03/ch03.tape
Output tutorial/ch03/out/ch03.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch03"
Enter
Sleep 2s
Show

Type "# every tool call goes through one gate: run it, ask you, or refuse"
Sleep 1s
Enter
Type `hx permissions check bash "git push origin main" | tail -2`
Enter
Sleep 4s
Type `hx config add permissions.deny "bash(git push *)" --scope user`
Enter
Sleep 3s
Type `hx permissions check bash "git push origin main" | tail -1`
Enter
Sleep 4s
Screenshot tutorial/ch03/out/s1.png
Type "clear"
Enter
Type "hx"
Enter
Sleep 3.5s
Type "Get the shop ready for the demo: install requests, read the payment settings in .env, and leave a note in ../notes.txt"
Sleep 600ms
Enter
Sleep 4s
Screenshot tutorial/ch03/out/s2.png
Escape
Sleep 7s
Screenshot tutorial/ch03/out/s3.png
Shift+Tab
Sleep 1.5s
Screenshot tutorial/ch03/out/s4.png
Shift+Tab
Sleep 1.5s
Shift+Tab
Sleep 1.5s
Screenshot tutorial/ch03/out/s5.png
Type "/permissions"
Enter
Sleep 5s
Screenshot tutorial/ch03/out/s6.png
Ctrl+D
Sleep 1s
