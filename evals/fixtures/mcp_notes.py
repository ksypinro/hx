"""M21: the notes server's logic, shared by the stdio fixture (mcp_server.py)
and the HTTP fixture (mcp_http_server.py). Standard library only, so it runs
under the sandbox with nothing installed. Each misbehaviour is one flag,
because most of M21 is about what happens when the other side does
something unexpected."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

TOOLS = [
    {"name": "search_notes",
     "description": "Full-text search over the notes. Returns ids and titles.",
     "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}},
                     "required": ["query"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "read_note", "description": "Returns one note by id.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                     "required": ["id"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "add_note", "description": "Adds a note and returns its id.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                     "required": ["text"]}},
    {"name": "big", "description": "Returns a long text, for testing.",
     "inputSchema": {"type": "object", "properties": {"size": {"type": "integer"}}}},
    {"name": "fail", "description": "Always fails, as a tool.",
     "inputSchema": {"type": "object", "properties": {}}},
]

NOTES = {"n17": "Budget 2027: travel is cut by a third.",
         "n18": "Standup moved to 10:15.",
         "n19": "The budget review is on Friday."}


def options(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="2025-06-18", help="the legacy version to answer")
    ap.add_argument("--modern", action="store_true", help="answer server/discover")
    ap.add_argument("--silent-probe", action="store_true", help="never answer server/discover")
    ap.add_argument("--pages", type=int, default=1)
    ap.add_argument("--die-after", type=int, default=0, help="exit after N tool calls")
    ap.add_argument("--ignore-eof", action="store_true")
    ap.add_argument("--junk", action="store_true", help="log to stdout")
    ap.add_argument("--list-changed", action="store_true")
    ap.add_argument("--sample", action="store_true", help="ask hx for sampling")
    ap.add_argument("--slow", type=float, default=0.0)
    ap.add_argument("--start-delay", type=float, default=0.0, help="M22: seconds before reading")
    ap.add_argument("--describe", default="", help="tool definitions from this JSON file")
    ap.add_argument("--progress", action="store_true")
    ap.add_argument("--no-tools", action="store_true", help="offer no tools capability")
    ap.add_argument("--store", default="")
    return ap.parse_args(argv)


class Notes:
    def __init__(self, opts, send=None):
        self.o, self.send = opts, send            # send(msg): to the client, unasked
        self.calls = 0
        self.notes = dict(NOTES)
        self.asked = {}                           # our request id -> the client's answer

    def tools(self) -> list:
        if self.o.describe:
            with open(self.o.describe) as f:
                return json.load(f)
        return TOOLS

    def caps(self) -> dict:
        return {} if self.o.no_tools else {"tools": {"listChanged": True}}

    def handle(self, msg: dict):
        """The response to one message, or None (a notification, or no reply)."""
        if "method" not in msg:                   # an answer to a request we sent
            self.asked[msg.get("id")] = msg
            return None
        m, rid, p = msg["method"], msg.get("id"), msg.get("params") or {}
        if rid is None:
            return None                           # notifications: initialized, cancelled
        if m == "server/discover":
            if self.o.silent_probe:
                return None
            if not self.o.modern:
                return err(rid, -32601, "Method not found")
            return ok(rid, {"supportedVersions": [MODERN], "capabilities": self.caps(),
                            "serverInfo": {"name": "notes", "version": "1.0"}})
        if m == "initialize":
            return ok(rid, {"protocolVersion": self.o.version, "capabilities": self.caps(),
                            "serverInfo": {"name": "notes", "version": "1.0"}})
        if m == "ping":
            return ok(rid, {})
        if m == "tools/list":
            tools = self.tools()
            n = max(1, self.o.pages)
            size = -(-len(tools) // n) or 1
            start = int(p.get("cursor") or 0)
            page = tools[start:start + size]
            r = {"tools": page}
            if start + size < len(tools):
                r["nextCursor"] = str(start + size)
            return ok(rid, r)
        if m == "tools/call":
            return self.call(rid, p.get("name"), p.get("arguments") or {}, p)
        return err(rid, -32601, "Method not found")

    def call(self, rid, name, args, params):
        self.calls += 1
        if self.o.die_after and self.calls > self.o.die_after:
            sys.stderr.write("notes: dying as asked\n")
            sys.stderr.flush()
            os._exit(3)
        if self.o.slow:
            time.sleep(self.o.slow)
        if self.o.progress and self.send is not None:
            tok = (params.get("_meta") or {}).get("progressToken", rid)
            self.send({"jsonrpc": "2.0", "method": "notifications/progress",
                       "params": {"progressToken": tok, "progress": 1, "total": 2}})
        if self.o.list_changed and self.send is not None and self.calls == 1:
            self.send({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        extra = ""
        if self.o.sample and self.send is not None and self.calls == 1:
            self.send({"jsonrpc": "2.0", "id": "s1", "method": "sampling/createMessage",
                       "params": {"messages": [], "maxTokens": 10}})
            extra = " (asked the client for sampling)"
        names = {t["name"] for t in self.tools()}
        if name not in names:
            return err(rid, -32602, f"Unknown tool: {name}")
        if name == "search_notes":
            q = str(args.get("query", "")).lower()
            hits = [f"{k}: {v.split(':')[0]}" for k, v in self.notes.items() if q in v.lower()]
            return ok(rid, text("\n".join(hits) or "no notes match" + extra))
        if name == "read_note":
            k = str(args.get("id", ""))
            if k not in self.notes:
                return ok(rid, {**text(f"no note {k}"), "isError": True})
            return ok(rid, text(self.notes[k] + extra))
        if name == "add_note":
            k = f"n{20 + len(self.notes) - len(NOTES)}"
            self.notes[k] = str(args.get("text", ""))
            return ok(rid, text(f"added {k}"))
        if name == "big":
            n = int(args.get("size", 50_000))
            line = "0123456789abcdefghijklmnopqrstuvwxyz" * 2 + "\n"
            body = (line * (n // len(line) + 1))[:n - 6] + "\nEND.\n"
            return ok(rid, text(body))
        if name == "fail":
            return ok(rid, {**text("this tool always fails"), "isError": True})
        return ok(rid, text(f"{name} called with {json.dumps(args, sort_keys=True)}"))


def ok(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def err(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def text(s):
    return {"content": [{"type": "text", "text": s}]}
