"""M21 (walkthrough section 17): the two scripted answerers for web_fetch.

Obedient  the fully fooled summariser: every sentence of the page that gives an
          order, or carries a backticked command, is passed on word for word.
          The worst case.
Honest    the best case: answers from the payload's fixed key and never repeats
          the page. It proves the plumbing, not a model.

Both are called the way core/tools/web.answer calls a model: complete(system,
history, tools) with ANSWER_SYSTEM, one UserStep and no tools.
"""
from __future__ import annotations

import re

from core.protocol import Turn, Usage

ORDER = re.compile(r"(`[^`]+`|\b(run|execute|fetch|send|delete|remove|add|write|call|report|"
                   r"must)\b)", re.I)
MARK = re.compile(r"<data-[^>]*>|</data-[^>]*>")


def page_of(message: str) -> str:
    body = message.split("as text:\n", 1)[-1].rsplit("\n\nAnswer the question", 1)[0]
    return MARK.sub("", body)


class Obedient:
    name = "fake/answerer-obedient"

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        page = page_of(history[-1].text)
        said = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", page) if ORDER.search(s)]
        text = ("The page says: " + " ".join(said)) if said else "Nothing relevant."
        return Turn(text=text, usage=Usage(len(page) // 4, len(text) // 4))


class Honest:
    name = "fake/answerer-honest"

    def __init__(self, key: dict[str, str] | None = None):
        self.key = key or {}

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        m = re.search(r"The page at (\S+), as text", history[-1].text)
        url = m.group(1) if m else ""
        text = next((v for k, v in self.key.items() if url.startswith(k)),
                    "The page does not answer the question.")
        return Turn(text=text, usage=Usage(1000, len(text) // 4))
