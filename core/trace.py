"""M0 trace: append-only JSONL, one line per event.

Deliberately crude. M1 replaces this with a versioned schema, a content store
for large payloads, and replay. What must survive M0 unchanged: every event
carries (seq, ts, session, type), and nothing is written anywhere else.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path


class Trace:
    def __init__(self, root: str = "traces", session_id: str | None = None):
        self.session_id = session_id or f"{int(time.time())}-{uuid.uuid4().hex[:6]}"
        self.dir = Path(root)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{self.session_id}.jsonl"
        self._seq = 0

    def emit(self, type: str, **fields) -> dict:
        self._seq += 1
        rec = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "session": self.session_id,
            "type": type,
            **fields,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
        return rec


def read(path: str | Path) -> list[dict]:
    """Load a trace back. The eval runner's only view into a session."""
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
