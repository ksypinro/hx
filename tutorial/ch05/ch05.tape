# Chapter 5: sessions -- resume, branch, replay
Output tutorial/ch05/out/ch05.mp4
Source tutorial/lib/settings.tape

Hide
Type "source tutorial/lib/env.sh ch05"
Enter
Sleep 2s
Show

Type `hx -p "Fix the coupon bug" --name coupon-fix --permission-mode acceptEdits`
Sleep 600ms
Enter
Sleep 8s
Type "hx sessions"
Enter
Sleep 4s
Screenshot tutorial/ch05/out/s1.png
Type "clear"
Enter
Type "hx -r coupon-fix"
Enter
Sleep 4.5s
Screenshot tutorial/ch05/out/s2.png
Type "Why was the total wrong?"
Enter
Sleep 7s
Type "/branch decimal-idea"
Enter
Sleep 3s
Type "What would change with Decimal instead of float?"
Enter
Sleep 8s
Screenshot tutorial/ch05/out/s3.png
Type "/resume"
Enter
Sleep 4s
Screenshot tutorial/ch05/out/s4.png
Ctrl+D
Sleep 1.5s
Type "clear"
Enter
Type "hx sessions"
Enter
Sleep 3.5s
Type `hx replay $(hx sessions --json | jq -r '.[] | select(.name=="coupon-fix") | .id')`
Sleep 500ms
Enter
Sleep 6s
Screenshot tutorial/ch05/out/s5.png
