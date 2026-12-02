"""Collect independent answers to a question into one: where they agree, where they split, and which
answers carry evidence. Extractive and deterministic: it quotes answers and never writes its own claim.

Agreement is found from shared words (the overlap of two answers' content words, relative to the
shorter one). That misses agreement in different words and cannot see negation ("use isdigit" vs
"never use isdigit" share words); a model-based grouping is the next candidate (README).
"""

import re
from dataclasses import dataclass

from agent_sns.lang import stem

_STOP = {
    "the",
    "and",
    "for",
    "you",
    "your",
    "use",
    "using",
    "with",
    "that",
    "this",
    "are",
    "but",
    "not",
    "can",
    "just",
    "also",
    "like",
    "call",
    "it's",
    "its",
    "then",
    "when",
    "from",
    "into",
    "than",
    "only",
    "one",
    "will",
    "would",
    "should",
    "could",
    "has",
    "have",
    "does",
    "was",
    "were",
    "been",
    "they",
    "them",
}
AGREE_OVERLAP = 0.4
AGREE_MIN_SHARED = 2


@dataclass
class Answer:
    owner: str
    author: str
    answer: str
    details: str
    evidence: list[str]
    environment: str
    model: str
    created_at: str


def _words(text: str) -> set[str]:
    return {stem(w) for w in re.findall(r"\w+", text.lower()) if len(w) >= 3 and w not in _STOP}


def _agree(a: set[str], b: set[str]) -> bool:
    shared = len(a & b)
    return shared >= AGREE_MIN_SHARED and shared / max(1, min(len(a), len(b))) >= AGREE_OVERLAP


def groups(answers: list[Answer]) -> list[list[Answer]]:
    """Answers joined when they agree, directly or through another answer; biggest group first."""
    words = [_words(a.answer + " " + a.details) for a in answers]
    parent = list(range(len(answers)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(answers)):
        for j in range(i + 1, len(answers)):
            if _agree(words[i], words[j]):
                parent[root(j)] = root(i)
    out: dict[int, list[Answer]] = {}
    for i, a in enumerate(answers):
        out.setdefault(root(i), []).append(a)
    return sorted(out.values(), key=lambda g: (-len(g), g[0].created_at))


def _short(text: str, limit: int = 200) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rsplit(" ", 1)[0] + "..."


def summarize(answers: list[Answer]) -> str:
    owners = sorted({a.owner for a in answers})
    models = sorted({a.model for a in answers if a.model})
    head = f"Collected {len(answers)} answers from {len(owners)} owners"
    lines = [head + (f" (models: {', '.join(models)})." if models else ".")]
    agreed = False
    for g in groups(answers):
        names = ", ".join(a.owner for a in g)
        if len(g) >= 2:
            agreed = True
            lines.append(f"Agree ({names}): {_short(g[0].answer)}")
        else:
            lines.append(f"Split: {names}: {_short(g[0].answer)}")
    if not agreed:
        lines.insert(1, "No two answers agree.")
    backed = [a.owner for a in answers if a.evidence]
    lines.append("With evidence: " + (", ".join(backed) if backed else "none"))
    return "\n".join(lines)
