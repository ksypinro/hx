"""M14 -- replay, with every reply passing through a stream (walkthrough sections 12, 20).

    python evals/stream_replay.py --fixtures   the committed recordings (free suite)
    python evals/stream_replay.py              + every local trace (traces/, not in git)

Each recording is replayed twice: as plain replay does it, and with a
RecordedModel whose replies are encoded as an OpenAI-dialect stream (random
fragments, interleaved parallel calls), folded back by core/stream.py, and
only then handed to the loop. The two results must be identical, recording
for recording: the same verdict, the same first divergence. That turns every
recorded session into a check that the streaming path changes nothing
downstream -- not the history, not context_sha, not a single tool call.
"""
from __future__ import annotations

import asyncio
import glob
import random
import sys
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import replay as R                                   # noqa: E402
from core.stream import OpenAIFold, fold_all                   # noqa: E402
from evals.streams import openai_chunks                        # noqa: E402

PlainModel = R.RecordedModel


class StreamedRecordedModel(PlainModel):
    rng = random.Random(14)
    folded = 0                     # proof the patch took: replies that went through a fold

    async def complete(self, system, history, tools, *, cache=None, on_delta=None):
        t = await super().complete(system, history, tools, cache=cache)
        StreamedRecordedModel.folded += 1
        folded, deltas = fold_all(OpenAIFold(), openai_chunks(t, self.rng))
        if on_delta is not None:
            for d in deltas:
                on_delta(d)
        return replace(folded, meta={**t.meta})


def verdict(path: str) -> str:
    try:
        r = asyncio.run(R.replay(path))
    except Exception as exc:                                    # noqa: BLE001
        return f"error {type(exc).__name__}"
    if r.ok:
        return "identical"
    d = r.divergences[0] if r.divergences else None
    return f"diverged {d.kind} t{d.turn}" if d else "diverged"


def main() -> None:
    fixtures_only = "--fixtures" in sys.argv
    paths = sorted(glob.glob(str(ROOT / "evals" / "fixtures" / "*.jsonl")))
    if not fixtures_only:
        paths += sorted(glob.glob(str(ROOT / "traces" / "*.jsonl")))
    t0 = time.monotonic()
    same = differ = 0
    identical = 0
    for p in paths:
        R.RecordedModel = PlainModel
        a = verdict(p)
        R.RecordedModel = StreamedRecordedModel
        b = verdict(p)
        R.RecordedModel = PlainModel
        if a == b:
            same += 1
            identical += a == "identical"
        else:
            differ += 1
            print(f"  DIFFERS  {Path(p).name}: plain {a!r}, streamed {b!r}")
    assert StreamedRecordedModel.folded > 0, "the streamed model was never used"
    print(f"{len(paths)} recordings, {StreamedRecordedModel.folded} replies folded: "
          f"{same} same verdict through a stream "
          f"({identical} identical), {differ} different, {time.monotonic() - t0:.0f}s")
    print(f"stream replay: {'PASS' if not differ else 'FAIL'}")
    raise SystemExit(1 if differ else 0)


if __name__ == "__main__":
    main()
