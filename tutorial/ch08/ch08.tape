# Chapter 8: hooks
Output tutorial/ch08/out/ch08.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch08"
Enter
Sleep 2s
Show

Type "cat ~/.hx/settings.json"
Enter
Sleep 5s
Type "clear"
Enter
Type `hx "Clean out the build directory, then you're done." --permission-mode acceptEdits`
Sleep 600ms
Enter
Sleep 3s
Screenshot tutorial/ch08/out/s0.png
Type "n"
Sleep 1s
Enter
Sleep 14s
Screenshot tutorial/ch08/out/s1.png
Type "/hooks"
Enter
Sleep 5s
Screenshot tutorial/ch08/out/s2.png
Ctrl+D
Sleep 1.5s
Type "clear"
Enter
Type "# this repository ships its own hooks in .hx/"
Sleep 1s
Enter
Type "cat .hx/settings.json"
Enter
Sleep 4s
Type "hx trust --list; hx permissions | head -4"
Enter
Sleep 4s
Screenshot tutorial/ch08/out/s3.png
Type "hx trust --yes"
Enter
Sleep 3s
Type "hx permissions | head -5"
Enter
Sleep 5s
Screenshot tutorial/ch08/out/s4.png
