# Chapter 6: context and cost
Output tutorial/ch06/out/ch06.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch06"
Enter
Sleep 2s
Show

Type `hx "The coupon tests fail. Find out why and fix it." --permission-mode acceptEdits`
Sleep 600ms
Enter
Sleep 11s
Type "/context"
Enter
Sleep 5s
Screenshot tutorial/ch06/out/s1.png
Type "/cost"
Enter
Sleep 5s
Screenshot tutorial/ch06/out/s2.png
Type "/compact"
Enter
Sleep 3.5s
Screenshot tutorial/ch06/out/s3.png
Type "1"
Sleep 5s
Type "/context"
Enter
Sleep 5s
Screenshot tutorial/ch06/out/s4.png
Ctrl+D
Sleep 1.5s
Type "clear"
Enter
Type "git checkout -q pricing.py   # start over"
Enter
Sleep 1s
Type `hx -p "Fix the coupon bug" --permission-mode acceptEdits --max-budget-usd 0.002 --output-format json | jq -c '{stop_reason, total_cost_usd}'; echo "exit $pipestatus[1]"`
Sleep 600ms
Enter
Sleep 8s
Screenshot tutorial/ch06/out/s5.png
