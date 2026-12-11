"""M21: the notes server over stdio (evals/fixtures/mcp_notes.py's logic)."""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_notes import Notes, options   # noqa: E402


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def main():
    o = options()
    if o.start_delay:
        time.sleep(o.start_delay)          # M22: a server slow to answer initialize
    srv = Notes(o, send)
    sys.stderr.write(f"notes: started (pid {os.getpid()})\n")
    sys.stderr.flush()
    if o.junk:
        sys.stdout.write("notes server listening (a log line on stdout, by mistake)\n")
        sys.stdout.flush()
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        r = srv.handle(msg)
        if r is not None:
            send(r)
    if o.ignore_eof:
        while True:
            time.sleep(1)


if __name__ == "__main__":
    main()
