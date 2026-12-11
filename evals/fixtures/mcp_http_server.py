"""M21: the notes server over streamable HTTP. `python mcp_http_server.py
[--json|--sse] [--session] [--expire] [--redirect URL] [notes flags]`; prints
its port on the first line of stdout."""
import argparse
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp_notes import Notes, options   # noqa: E402


def serve(argv=None, port=0):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sse", action="store_true", help="answer tools/call as a stream")
    ap.add_argument("--session", action="store_true", help="hand out an Mcp-Session-Id")
    ap.add_argument("--expire", action="store_true", help="forget the session once")
    ap.add_argument("--redirect", default="")
    ap.add_argument("--require-header", default="", help="K: V that must be sent")
    mine, rest = ap.parse_known_args(argv)
    srv = Notes(options(rest))
    state = {"session": None, "expired": False, "seen": []}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_DELETE(self):
            state["seen"].append(("DELETE", dict(self.headers)))
            self.send_response(204)
            self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(n)
            state["seen"].append(("POST", dict(self.headers)))
            if mine.redirect:
                self.send_response(307)
                self.send_header("Location", mine.redirect)
                self.end_headers()
                return
            if mine.require_header:
                k, _, v = mine.require_header.partition(": ")
                if self.headers.get(k) != v:
                    self.send_response(401)
                    self.end_headers()
                    return
            if "application/json" not in (self.headers.get("accept") or "") or \
                    "text/event-stream" not in (self.headers.get("accept") or ""):
                self.send_response(406)
                self.end_headers()
                return
            msg = json.loads(body)
            sid = self.headers.get("mcp-session-id")
            if mine.session and msg.get("method") not in ("initialize", "server/discover"):
                if sid != state["session"]:
                    self.send_response(400 if sid is None else 404)
                    self.end_headers()
                    return
                if mine.expire and not state["expired"] and msg.get("method") == "tools/call":
                    state["expired"] = True
                    state["session"] = None
                    self.send_response(404)
                    self.end_headers()
                    return
            r = srv.handle(msg)
            if r is None:
                self.send_response(202)
                self.end_headers()
                return
            if mine.sse and msg.get("method") == "tools/call":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                prog = {"jsonrpc": "2.0", "method": "notifications/progress",
                        "params": {"progressToken": msg["id"], "progress": 1}}
                for m in (prog, r):
                    self.wfile.write(b"event: message\ndata: " + json.dumps(m).encode() + b"\n\n")
                self.wfile.flush()
                return
            data = json.dumps(r).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            if mine.session and msg.get("method") == "initialize":
                state["session"] = uuid.uuid4().hex
                self.send_header("Mcp-Session-Id", state["session"])
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    httpd = ThreadingHTTPServer(("127.0.0.1", port), H)
    httpd.state = state
    return httpd


if __name__ == "__main__":
    httpd = serve(sys.argv[1:])
    print(httpd.server_address[1], flush=True)
    httpd.serve_forever()


def start_in_thread(argv=None):
    """For tests: (url, server); server.shutdown() stops it."""
    httpd = serve(argv)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{httpd.server_address[1]}/mcp", httpd
