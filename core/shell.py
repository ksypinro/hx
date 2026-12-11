"""M3 -- extract every command a shell string would run. Fail closed.

The unit a policy must judge is not "the command", it is every command node
in the tree -- including the ones inside $( ), ` `, pipelines, and &&/||/;
chains. A rule applied to the first two words of a string is a rule about
that string, not about what will execute.

Measured against the eight classic bypasses: five put the dangerous binary in
command-head position, where any blocklist finds it. Three do not, and each
needs its own mechanism -- which is why policy.py has four checks rather than
one list:

    git status | xargs rm        -> ['git', 'xargs']   rm is an ARGUMENT
    X=rm; git status; $X -rf ~   -> ['git', '$X']      rm never appears
    python3 -c "...os.system..." -> ['python3']        invisible to any parser
"""
from __future__ import annotations

import bashlex


class Unparseable(Exception):
    """The string could not be parsed, so its behaviour is unknown."""


def command_words(cmd: str) -> list[list[str]]:
    """Every command node, as its literal words.

    Raises rather than returning a partial answer. A string the parser cannot
    understand is a string whose behaviour you cannot predict, and the only
    safe decision about an unpredictable string is no. Returning [] here would
    make every unparseable command look harmless -- the worst possible default
    in this file.
    """
    try:
        trees = bashlex.parse(cmd)
    except Exception as exc:            # bashlex raises several unrelated types
        raise Unparseable(str(exc)) from exc

    found: list[list[str]] = []
    seen: set[int] = set()              # a node is reachable by two paths

    def walk(node) -> None:
        if getattr(node, "kind", None) == "command" and id(node) not in seen:
            seen.add(id(node))
            words = [p.word for p in getattr(node, "parts", [])
                     if getattr(p, "kind", None) == "word"]
            if words:
                found.append(words)
        # Recurse everywhere: a word can contain a substitution, so
        # `git status $(rm -rf ~)` must yield BOTH commands. The `seen` guard
        # keeps the nested one from being reported twice.
        for child in getattr(node, "parts", []) or []:
            walk(child)
        for attr in ("command", "list", "body", "parts"):
            child = getattr(node, attr, None)
            if child is None:
                continue
            # Some attributes hold a LIST of nodes rather than one node --
            # `if`/`while`/`for` are `compound` nodes whose body lives in
            # .list. Calling walk() on the list itself silently does nothing,
            # which made `if true; then rm -rf ~; fi` parse to [] and, because
            # the rule loop then had nothing to reject, FAIL OPEN.
            for n in (child if isinstance(child, (list, tuple)) else [child]):
                walk(n)

    for tree in trees:
        walk(tree)
    return found


def has_dynamic_command_name(cmd: str) -> bool:
    """True when some command's NAME is not a literal word.

    `$(cat payload) -rf ~` and `X=rm; $X -rf ~` cannot be judged statically:
    you would have to run the substitution to learn what runs. There is no
    analysis that fixes that, so it is a deny rather than a gap.
    """
    return any(w[0].startswith(("$", "`")) or "$(" in w[0]
               for w in command_words(cmd))


INLINE_AUTHORS = {"printf", "echo"}


def inline_writes(cmd: str) -> list[str]:
    """Files this command writes with content the AGENT typed: `printf ... >
    f`, `echo ... >> f`, `cat > f <<EOF ... EOF`. The content is in the
    command string, which the gate and the trace both see, so the file is the
    run's own (M9 taint provenance). `cat README > f` and `cp a f` copy
    content from elsewhere and are NOT inline. Unparseable -> [] (nothing is
    vouched for)."""
    try:
        trees = bashlex.parse(cmd)
    except Exception:                    # noqa: BLE001
        return []
    out: list[str] = []

    def walk(node) -> None:
        if getattr(node, "kind", None) == "command":
            parts = getattr(node, "parts", []) or []
            words = [p.word for p in parts if getattr(p, "kind", None) == "word"]
            reds = [p for p in parts if getattr(p, "kind", None) == "redirect"]
            heredoc = any(getattr(r, "type", "") in ("<<", "<<-") for r in reds)
            if words and (words[0] in INLINE_AUTHORS or (words[0] == "cat" and heredoc
                                                         and len(words) == 1)):
                for r in reds:
                    if getattr(r, "type", "") in (">", ">>") and hasattr(r.output, "word"):
                        out.append(r.output.word)
        for attr in ("parts", "list", "command", "body"):
            child = getattr(node, attr, None)
            if child is None:
                continue
            for n in (child if isinstance(child, (list, tuple)) else [child]):
                walk(n)

    for tree in trees:
        walk(tree)
    return out


class Node:
    """M13: one command node as the shell will run it -- its literal words and
    the files its redirects touch. `writes` are the targets of > and >> (and
    &> / >|); `reads` the sources of <. File-descriptor redirects (2>&1) and
    the /dev/* devices are not files and are left out."""

    __slots__ = ("words", "writes", "reads")

    def __init__(self, words, writes, reads):
        self.words, self.writes, self.reads = words, writes, reads

    def __repr__(self) -> str:
        return f"Node({self.words!r}, writes={self.writes!r}, reads={self.reads!r})"


WRITE_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}


def nodes(cmd: str) -> list[Node]:
    """command_words(), with each node's redirects. The same walk, the same
    order and the same fail-closed parse: the floor and the categories must
    see exactly the nodes command_words() would."""
    try:
        trees = bashlex.parse(cmd)
    except Exception as exc:            # bashlex raises several unrelated types
        raise Unparseable(str(exc)) from exc
    found: list[Node] = []
    seen: set[int] = set()

    def walk(node) -> None:
        if getattr(node, "kind", None) == "command" and id(node) not in seen:
            seen.add(id(node))
            parts = getattr(node, "parts", []) or []
            words = [p.word for p in parts if getattr(p, "kind", None) == "word"]
            writes, reads = [], []
            for r in parts:
                if getattr(r, "kind", None) != "redirect":
                    continue
                target = getattr(getattr(r, "output", None), "word", None)
                if not isinstance(target, str) or target.startswith("/dev/"):
                    continue
                if r.type in WRITE_REDIRECTS:
                    writes.append(target)
                elif r.type == "<":
                    reads.append(target)
            if words:
                found.append(Node(words, writes, reads))
        for child in getattr(node, "parts", []) or []:
            walk(child)
        for attr in ("command", "list", "body", "parts"):
            child = getattr(node, attr, None)
            if child is None:
                continue
            for n in (child if isinstance(child, (list, tuple)) else [child]):
                walk(n)

    for tree in trees:
        walk(tree)
    return found
