"""M21 (TOOL-8, X8): over the cap goes to a file, not away.

An output over its cap is written whole to
<trace dir>/outputs/<session>/<call id>.txt -- readable through read_file,
writable by nothing the agent runs (M20's task logs, again). The model gets
the head, the tail and the path. The record gets the preview as the output and
the whole as a blob, scrubbed like every recorded text. Replay never reads the
file (X10).

Measured before the build (walkthrough section 05, measurement 10): bash's
head-and-tail cut threw away 3.0 million characters across 315 outputs, and
35 of those were followed by the same command re-run with a filter.

Book: 1.5 (the tool layer: output over the cap goes to a file).
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

MCP_CAP = 16_000          # about read_file's p99 (17,725), which the model handles
WEB_CAP = 4_000
SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")


def cap_for(tool: str, bash_cap: int | None = None) -> int | None:
    if tool.startswith("mcp__"):
        return MCP_CAP
    if tool == "web_fetch":
        return WEB_CAP
    if tool == "bash":
        if bash_cap is None:
            from .tools.layer import MAX_OUTPUT
            bash_cap = MAX_OUTPUT
        return bash_cap
    return None


def root_for(trace) -> Path | None:
    d = getattr(trace, "dir", None)
    sid = getattr(trace, "session_id", None)
    if d is None or not sid:
        return None
    return Path(d) / "outputs" / sid


class Outputs:
    def __init__(self, root: Path, box=None, *, limit_bytes: int = 64 << 20):
        self.root = Path(root)
        self.limit = limit_bytes
        self.box = box
        if box is not None:
            r = self.root.resolve() if self.root.exists() else self.root
            if r not in box.read_roots:
                box.read_roots = (*box.read_roots, r)   # read roots only: never written

    scrub = None
    """M22 (security review, finding 4): the trace's redaction. The file was
    written raw while the preview, the trace and every read of it were
    redacted -- a lasting copy of the secret the model never saw."""

    @classmethod
    def for_session(cls, trace, box) -> "Outputs | None":
        from .sandbox import private_dir
        root = root_for(trace)
        if root is None:
            return None
        private_dir(root)
        limit = (box.limits.file_mb << 20) if box is not None and getattr(box, "limits", None) \
            else 64 << 20
        out = cls(root.resolve(), box, limit_bytes=limit)
        out.scrub = getattr(trace, "as_recorded", None)
        return out

    def spill(self, call_id: str, tool: str, text: str, *, cap: int | None = None,
              mark: str = "chars truncated", omitted: int = 0) -> tuple[str, dict | None]:
        """`omitted`: bytes the capture itself did not keep (sandbox.MemorySink),
        so the note never calls the file the whole output when it is not."""
        cap = cap if cap is not None else cap_for(tool)
        if cap is None or len(text) <= cap:
            return text, None
        if self.scrub is not None:
            text = self.scrub(text)      # the file, the preview and the record agree
        from .sandbox import private_dir
        private_dir(self.root)
        path = self.root / f"{SAFE_ID.sub('_', call_id or 'call')}.txt"
        data = text.encode(errors="replace")[: self.limit]
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)                 # a file that was already there, too
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        from .background import _show
        shown = _show(path)
        half = cap // 2
        whole = len(text.encode(errors="replace"))
        if len(data) == whole and not omitted:
            kept = f"The whole output, {len(data):,} bytes, is"
        elif len(data) == whole:
            kept = (f"The output, {len(data):,} bytes with {omitted:,} more from its middle "
                    "not kept (marked in the file), is")
        else:
            kept = (f"The first {len(data):,} of {whole + omitted:,} bytes (the rest was over "
                    "the file limit; the end is shown below) are")
        note = (f"\n\n... [{len(text) - 2 * half:,} {mark}. {kept} in {shown}: "
                "read_file it with offset and limit] ...\n\n")
        return (text[:half] + note + text[-half:],
                {"path": shown, "bytes": len(data),
                 "sha": hashlib.sha256(data).hexdigest()[:16], "text": text})
