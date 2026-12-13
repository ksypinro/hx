# Chapter 11: print mode, for scripts and CI
Output tutorial/ch11/out/ch11.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch11"
Enter
Sleep 2s
Show

Hide
Type "use fix && clear"
Enter
Sleep 500ms
Show
Type `hx -p "Fix the coupon bug" --permission-mode acceptEdits; echo "exit $?"`
Sleep 600ms
Enter
Sleep 8s
Hide
Type "use msg"
Enter
Sleep 300ms
Show
Type `git diff | hx -p "Write a one-line commit message for this diff"`
Sleep 600ms
Enter
Sleep 5s
Screenshot tutorial/ch11/out/s1.png
Type "clear"
Enter
Type `git diff | hx -p "Write a one-line commit message" --output-format json | jq '{result, total_cost_usd, num_turns}'`
Sleep 600ms
Enter
Sleep 5s
Type `git diff | hx -p "Write a one-line commit message" --output-format stream-json | jq -c '{type}'`
Sleep 600ms
Enter
Sleep 6s
Screenshot tutorial/ch11/out/s2.png
Hide
Type "use fix"
Enter
Sleep 300ms
Show
Type "clear"
Enter
Type "git checkout -q pricing.py   # start over, as CI would"
Enter
Sleep 1s
Type `hx -p "Fix the coupon bug" --permission-mode dontAsk --output-format json | jq '{is_error, denied: [.permission_denials[] | {tool, rule}]}'`
Sleep 600ms
Enter
Sleep 9s
Screenshot tutorial/ch11/out/s3.png
