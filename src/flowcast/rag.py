"""Tiny retrieval layer over the planning knowledge base (RAG without extra deps).

Markdown playbooks in ``flowcast/playbooks`` are split into sections and ranked with BM25.
Swap this for a vector store when the knowledge base grows; the tool interface
(`search_playbook`) stays the same.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from importlib import resources

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an the of to in on and or for is are be it its that this with as at by".split())


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


@dataclass(frozen=True)
class Passage:
    doc: str
    heading: str
    text: str


def load_passages() -> list[Passage]:
    out: list[Passage] = []
    for entry in sorted(resources.files("flowcast.playbooks").iterdir(), key=lambda p: p.name):
        if not entry.name.endswith(".md"):
            continue
        doc, heading, buf = entry.name[:-3], "", []
        for line in entry.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                if buf:
                    out.append(Passage(doc, heading, " ".join(buf).strip()))
                heading, buf = line[3:].strip(), []
            elif line.startswith("# "):
                continue
            elif line.strip():
                buf.append(line.strip())
        if buf:
            out.append(Passage(doc, heading, " ".join(buf).strip()))
    return out


class KnowledgeBase:
    def __init__(self, passages: list[Passage] | None = None, k1: float = 1.4, b: float = 0.75):
        self.passages = passages if passages is not None else load_passages()
        self.k1, self.b = k1, b
        self.docs = [tokenize(f"{p.heading} {p.text}") for p in self.passages]
        self.avgdl = sum(map(len, self.docs)) / max(1, len(self.docs))
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3) -> list[tuple[float, Passage]]:
        q = tokenize(query)
        scored = []
        for p, d in zip(self.passages, self.docs, strict=True):
            tf = Counter(d)
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (
                        f + self.k1 * (1 - self.b + self.b * len(d) / self.avgdl)
                    )
            if s > 0:
                scored.append((s, p))
        return sorted(scored, key=lambda x: -x[0])[:k]
