# Chapter 4: undo anything -- checkpoints and /rewind. vhs tutorial/ch04/ch04.tape
Output tutorial/ch04/out/ch04.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch04"
Enter
Sleep 2s
Show

Type "hx --permission-mode acceptEdits"
Enter
Sleep 3.5s
Type "Rename line_total to price_line everywhere."
Sleep 600ms
Enter
Sleep 9s
Screenshot tutorial/ch04/out/s1.png
Type "/diff"
Enter
Sleep 5s
Screenshot tutorial/ch04/out/s2.png
Escape
Sleep 200ms
Escape
Sleep 3s
Screenshot tutorial/ch04/out/s3.png
Type "1"
Sleep 3s
Screenshot tutorial/ch04/out/s4.png
Type "3"
Sleep 4s
Screenshot tutorial/ch04/out/s6.png
Type "/diff"
Enter
Sleep 3s
Ctrl+D
Sleep 1.5s
Type "git status --short; grep -c line_total pricing.py cart.py"
Enter
Sleep 4s
Screenshot tutorial/ch04/out/s5.png
