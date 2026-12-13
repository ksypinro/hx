# Chapter 2: a first task. vhs tutorial/ch02/ch02.tape (from the hx root)
Output tutorial/ch02/out/ch02.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch02"
Enter
Sleep 2s
Show

Type "python3 -m unittest 2>&1 | tail -3"
Enter
Sleep 3s
Type "hx"
Enter
Sleep 4s
Screenshot tutorial/ch02/out/s1.png
Type "The coupon tests fail. Find out why and fix it."
Sleep 600ms
Enter
Sleep 6s
Screenshot tutorial/ch02/out/s2.png
Type "2"
Sleep 5s
Screenshot tutorial/ch02/out/s3.png
Sleep 3s
Type "/status"
Enter
Sleep 4s
Screenshot tutorial/ch02/out/s4.png
Ctrl+D
Sleep 2s
Type "git diff --stat"
Enter
Sleep 3s
Screenshot tutorial/ch02/out/s5.png
