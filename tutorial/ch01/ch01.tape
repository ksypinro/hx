# Chapter 1: install and check. vhs tutorial/ch01/ch01.tape (from the hx root)
Output tutorial/ch01/out/ch01.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch01"
Enter
Sleep 2s
Show

Type "# install once:  pipx install git+https://github.com/ksypinro/hx"
Sleep 1.5s
Enter
Type "hx --version"
Enter
Sleep 2s
Type "hx doctor"
Enter
Sleep 9s
Screenshot tutorial/ch01/out/s1.png
Type "clear"
Enter
Type "# the key lives in ~/.hx/.env, mode 600, outside every project"
Sleep 1.5s
Enter
Type "hx config list"
Enter
Sleep 5s
Type "hx config set model anthropic/claude-sonnet-4.5"
Enter
Sleep 3s
Type "hx config get model"
Enter
Sleep 4s
Screenshot tutorial/ch01/out/s2.png
Type "clear"
Enter
Type "hx --help | head -24"
Enter
Sleep 7s
Screenshot tutorial/ch01/out/s3.png
