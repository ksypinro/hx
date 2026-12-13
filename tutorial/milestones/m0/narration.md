# M0 · The walking skeleton: narration

The episode's captions, shot by shot, as a script for a voice-over. Times are
seconds from the start of each shot. Written by `lib/render.py --narration`
from `episode.js`: edit the captions there, then regenerate this file.

## cold · coldopen, 17 s

- **  0.5** M0's loop, fed the moves a real model made on this bug. The commands run for real.
- **  6.2** Each line on the left is one event in the trace M0 writes.
- ** 11.0** In turn 4 the agent rewrites calc.py, and the grader passes.

## title · title, 7 s

- **  0.8** How hx was built, one milestone at a time. This is milestone 0.

## why1 · skeleton, 28 s

- **  0.5** The tempting plan: build each part properly, then connect them.
- **  6.2** Each bar fills slowly, and none of the parts has met the others yet.
- ** 11.0** You find out whether they fit together only at the very end.
- ** 15.0** A walking skeleton goes the other way: the thinnest version of every part, wired end to end.
- ** 21.2** It is crude on purpose. But it solves one real task, and every later milestone deepens it.

## why2 · cards, 27 s

- **  0.5** Why build it this way? Three reasons.
- **  3.0** One: the risk in a harness is the seams between parts, and a skeleton finds them first.
- **  9.0** Two: it gives you numbers to beat. Every later milestone is measured against these.
- ** 15.0** Three: the habit of running the whole suite after every change starts while the suite is small.
- ** 21.3** So M0 builds every part, as crudely as it can, and proves that the whole thing works.

## hld-ctx · diagram, 19 s

- **  0.5** Start from the outside. hx sits between four things.
- **  4.0** A developer gives it a task, and it talks to a model through an LLM API.
- **  8.8** It runs commands in a workspace, and it writes down everything it does.
- ** 13.5** Open the box, and M0 has seven parts. None of them exists yet.

## hld-parts · diagram, 27 s

- **  0.4** At the centre is the loop: assemble a prompt, call the model, run the tools, append the results, repeat.
- **  7.3** Around it: a model layer that hides each provider, one tool, and a trace.
- ** 13.3** Then the parts that check it: a test task called G1, and a dashboard that grades it.
- ** 18.9** The numbers are the build order. Each part sits on the ones before it, so each can be shown working the moment it exists.

## hld-turn · diagram, 26 s

- **  0.5** Here is one turn, end to end. The task goes in.
- **  3.6** The loop assembles a prompt and sends it to the model.
- **  7.2** The reply asks for a tool. The loop runs it in the workspace.
- ** 11.3** The result joins the history, and every step is written to the trace.
- ** 15.9** Then it repeats, until the model stops calling tools, or 25 turns pass.
- ** 20.6** That is the whole design. Later milestones deepen these parts, or add new ones.

## hld-dod · diagram, 14 s

- **  0.6** M0 is done when these six things are true.
- **  4.4** We will tick them off as the parts land, and the dashboard checks the last ones.
- ** 10.6** Part one: the trace.

## p1-card · part, 30 s

- **  0.5** Part one: the trace. Its job is to write down every step, as it happens.
- **  5.3** In M0, every run must leave a trace that opens and closes cleanly.
- ** 11.3** The loop writes to it, the file lands in traces/, and the dashboard reads it back.
- ** 17.3** It comes first because everything else writes into it. One JSON object per line, appended, never rewritten.
- ** 24.4** It is crude: no versioning, no redaction. M1 replaces it.

## p1-code · code, 21 s

- **  0.3** Here is all of it: forty lines.
- **  2.4** emit() stamps four fields on every event: a sequence number, a timestamp, the session, and the type.
- **  9.0** Each event is appended as one line, so nothing already written can be lost.
- ** 15.0** And read() turns the file back into a list. That is all the dashboard will ever see of a run.

## p1-demo · terminal demo, 22 s

- **  0.4** Try it in a Python prompt, inside the M0 code.
- **  5.4** Each emit() returns its record: sequence number, time, session and type.
- ** 13.4** On disk, the same two events: one JSON line each, in traces/.

## p1-out · diagram, 13 s

- **  0.4** Zoom back out. The trace is real now.
- **  3.6** hx can record what happened, though nothing produces events yet.
- **  9.8** Part two: the one tool.

## p2-card · part, 30 s

- **  0.5** Part two: tools. In M0 that means exactly one: run_bash.
- **  4.2** Through that single command, the model must inspect files, edit them, and check its work.
- ** 10.2** The loop calls run(), which starts bash in the workspace.
- ** 16.2** Three small decisions make it usable: exit codes, head-and-tail output, and a description written for the model.
- ** 23.7** It is bad on purpose. M2 measures how bad, then replaces it.

## p2-code1 · code, 17 s

- **  0.3** The tool is declared once, in neutral terms.
- **  3.2** Two limits keep one command from swamping the loop: time and output size.
- **  8.2** The description is prompt text, not a code comment. The model reads it on every single call.

## p2-code2 · code, 22 s

- **  0.3** Then the runner.
- **  1.9** Output that is too long keeps its first and last half, because errors usually end up at the bottom.
- **  8.5** Each call starts a shell in the workspace, and kills it after sixty seconds.
- ** 15.0** And every result starts with its exit code, so a silent failure is never mistaken for success.

## p2-demo · terminal demo, 35 s

- **  0.4** Call it directly, on the G1 workspace.
- **  8.6** Every result starts with its exit code. Then the output: here, calc.py.
- ** 15.4** Run the buggy function: [0, 1, 3] instead of [1, 3, 6]. That is G1's bug.
- ** 20.8** A failing command comes back with its exit code and its error.
- ** 26.0** A huge output is cut to about 4,000 characters, with a note of what was dropped.

## p2-out · diagram, 14 s

- **  0.4** Back out. Tools are built, but still unconnected: there is no loop to call them yet.
- **  6.0** hx can act on a workspace. Note the warning: nothing is sandboxed until M3.
- ** 11.0** Part three: the model layer.

## p3-card · part, 33 s

- **  0.5** Part three: the model layer. Four small files, and the one part M0 builds properly.
- **  6.0** The requirement: the same harness runs on more than one provider, and adding one never touches the loop.
- ** 13.0** The loop calls complete(). Behind it, an adapter speaks the provider's dialect.
- ** 19.6** Why build this part properly, when everything else is crude? Because retrofitting it later means rewriting the loop.
- ** 27.3** Retries and caching wait for M4.

## p3-code1 · code, 22 s

- **  0.3** protocol.py is the vocabulary the loop speaks. It imports no SDK at all.
- **  5.1** A Turn is one reply from the model, normalised: text, tool calls, a finish reason, token usage.
- ** 11.4** And the history is a list of three kinds of step: the user, the assistant, and tool results.

## p3-code2 · code, 14 s

- **  0.3** ModelClient is the socket the loop plugs into.
- **  3.4** Anything with a name and this complete() method counts as a model. Remember that: it is how the tests get a free one.

## p3-dialects · dialects, 23 s

- **  0.5** Here is why the adapters exist. One history, from M0's own smoke test.
- **  5.2** The OpenAI dialect wants a system message and one message per tool result: five messages.
- ** 11.7** Anthropic's wants the system prompt outside, and both results merged into one user message: three.
- ** 18.2** Same history, two wire formats. The loop never sees either.

## p3-demo · terminal demo, 17 s

- **  0.4** Ask the factory for a client, with no key set.
- **  4.0** It fails with the fix: which variable, where to get a key, which file it read.
- ** 11.4** The same for Anthropic: every provider fails the same helpful way.

## p3-out · diagram, 14 s

- **  0.4** Back out. Three parts built, and still no arrows between them.
- **  5.4** hx can ask any provider for a turn. Next comes the part that connects everything.
- ** 10.8** Part four: the loop.

## p4-card · part, 31 s

- **  0.5** Part four: the loop, the spine that every later milestone changes.
- **  4.9** It must always stop: when the model stops calling tools, or after 25 turns. And it must always leave a trace.
- ** 12.2** It talks to the model only through the protocol, to tools through run(), and to the trace through emit().
- ** 19.2** Look for what is missing: no provider name, anywhere. And the default stop reason is max_turns.
- ** 25.6** Permissions, compaction and stop checks arrive in M3, M5 and M6.

## p4-code1 · code, 25 s

- **  0.3** Here is run_session.
- **  1.9** Notice the first decision: the stop reason starts as max_turns. A loop that has to be told to stop is a loop that stops.
- **  9.9** Up to 25 turns. Each one starts by assembling the prompt.
- ** 14.4** Then exactly one call to the model, through the protocol.
- ** 19.4** The reply joins the history. If it asks for no tools, the session ends cleanly.

## p4-code2 · code, 22 s

- **  0.3** Then each tool call in the reply.
- **  2.5** It is traced before it runs.
- **  7.0** If the model sent broken JSON, that becomes an error message the model can fix, not a crash.
- ** 13.1** Otherwise the tool runs, and its output is traced and appended as one step.
- ** 18.1** Whatever happens, the trace ends with session_end.

## p4-code3 · code, 21 s

- **  0.3** To test the loop without paying for a model, M0 plugs FakeModel into the same socket.
- **  6.0** It is just a script of Turns, with a name.
- ** 12.0** It picks the next turn by counting assistant steps in the history, so it is stateless, like a real client.

## p4-demo · terminal demo, 17 s

- **  0.4** Check the claim: what does the loop import?
- **  3.0** The protocol, tools and trace. Nothing from any provider.
- **  6.6** And no provider name appears anywhere in the file: zero matches.
- ** 10.8** Now M0's smoke tests: five checks, no key, under a second.

## p4-out · diagram, 21 s

- **  0.4** Back out, and the arrows light up: the loop connects the model layer, tools and trace.
- **  6.1** Two items are done: every run leaves a trace, and the loop cannot run forever.
- ** 11.3** And note the arrow that is not there. The loop never imports a provider.
- ** 18.1** Part five: main.py, and the first real run.

## p5-card · part, 24 s

- **  0.5** Part five: main.py, the front door.
- **  2.8** It takes a task file and a workspace, and picks a provider and model.
- **  8.2** Then it hands everything to the loop.
- ** 12.8** There is no logic here, only wiring. And the model is built outside the loop, then handed in.
- ** 19.0** That last detail is what lets us run G1 for free.

## p5-code1 · code, 12 s

- **  0.3** main.py builds a trace and a model client, then runs one session.
- **  6.2** Running it for real costs money, because build() makes a client for a paid API.

## p5-code2 · code, 19 s

- **  0.3** So this episode uses play.py: main.py with one line changed.
- **  4.3** Instead of a paid client, it plugs in M0's FakeModel, loaded with what a real model answered when it solved G1.
- ** 11.7** Only the model's answers are recorded. The loop, tools and trace are M0's, and every command really runs.

## p5-run · diagram, 38 s

- **  0.5** Here is that run, paced from its real trace. Each dot is one event.
- **  5.0** The task goes in. The loop asks the model, which asks to look at calc.py.
- ** 11.5** It tests the function, finds the bug, and rewrites the file with a heredoc.
- ** 21.5** Then it checks the fix, reads the file once more, and stops calling tools.
- ** 29.5** Seven turns, 6 commands, and every event is in the trace on the right.

## p5-demo · terminal demo, 23 s

- **  0.4** The same run in a terminal: a scratch copy of the workspace, then play.py.
- **  5.8** end_turn after seven turns. Then the grader, on the agent's copy: PASS.
- ** 14.2** And the trace says what the agent actually did: every command it ran.

## p5-out · diagram, 13 s

- **  0.4** Back out: main.py is built, and the path from developer to workspace is complete.
- **  5.8** hx can solve G1. But who decides whether it really did?
- **  9.6** Part six: the Gym.

## p6-card · part, 29 s

- **  0.5** Part six: the Gym. One task, called G1, and a way to grade it.
- **  4.6** A grader is only useful if it fails before the fix and passes after one.
- ** 10.6** The dashboard copies only the workspace folder for the agent. The grader stays behind.
- ** 16.4** So the agent can never read or edit its own test. And oracle.py, a known-good fix, proves the grader can pass.
- ** 23.7** Harder tasks join the same Gym in later milestones.

## p6-code · code, 17 s

- **  0.3** test.sh is the grader. It runs from the workspace, after the session ends.
- **  5.2** Four cases, including the edges: an empty list and a negative number.
- ** 10.7** It exits zero only if every case is right.

## p6-demo · terminal demo, 22 s

- **  0.4** The task, as the agent sees it.
- **  7.6** The grader on the untouched code: it fails, and says why.
- ** 12.8** And the dashboard's own check: fails on the original, passes with the oracle. ok.

## p6-out · diagram, 12 s

- **  0.4** Back out. The Gym is built, and one more item is done: the grader is proved honest.
- **  6.0** hx can tell whether a task was solved. Last part: the dashboard.

## p7-card · part, 30 s

- **  0.5** Part seven: the dashboard. One command that tells you whether a change helped.
- **  5.7** It checks each grader, runs G1 five times on fresh copies, and saves a snapshot.
- ** 12.3** It drives the loop directly, and reads the traces back for its numbers.
- ** 18.1** Every number comes from a trace, and every snapshot names the model that produced it.
- ** 24.1** It costs real money to run. M1 adds a free check that runs first.

## p7-code · code, 19 s

- **  0.3** Its heart is collect().
- **  1.9** First the grader check. If a grader is broken, nothing else runs.
- **  7.4** Then every seed, each in a fresh copy of the workspace.
- ** 12.9** And three numbers per solved run: turns, tokens, and trace events.

## p7-numbers · table, 24 s

- **  0.5** And here are M0's real results, from the snapshots it committed.
- **  4.8** Both models pass G1 five times out of five.
- **  7.6** GPT-4o mini needs about twice the turns. Same harness, different model.
- ** 16.0** One honest caveat: both went through OpenRouter. So this shows two model families, not two providers.

## p7-demo · terminal demo, 23 s

- **  0.4** The dashboard with no key refuses to spend anything, and names the fix.
- **  7.0** So print its comparison table from the two committed snapshots instead.
- ** 16.2** This is the table every later milestone starts from.

## p7-out · diagram, 13 s

- **  0.4** Back out. The dashboard is built, and the last three items are done.
- **  6.2** Six of six. M0 is a working harness, with a yardstick.

## fin-map · diagram, 34 s

- **  0.5** M0 is not a draft to be embarrassed about. Its weaknesses are chosen, and each one is the reason for a later milestone.
- **  8.4** The trace has no version. The one tool is blunt. Nothing is sandboxed, and nothing asks permission.
- ** 15.2** No caching, unbounded history, no check on "done", and tool output is trusted.
- ** 22.2** The first to go is the trace. M1 replaces it, and adds replay.
- ** 28.6** Every test after that runs for free.

## end · end, 16 s

- **  0.5** That is M0: seven crude parts, one task solved, and numbers to beat.
- **  6.0** Next, M1: traces you can replay.
- ** 10.0** To build it yourself, start with the lab. M0's own tests tell you when each part is done.
