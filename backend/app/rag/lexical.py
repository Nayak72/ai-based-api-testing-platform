"""Small dependency-free BM25 index used for lexical retrieval and hybrid ranking."""
from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r"[a-z0-9]+")
# Generic words that dominate API prose without distinguishing sections.
STOPWORDS = frozenset("""a an and are as at be by for from has have how if in into is it its of on or that the this
to was were will with when what which who why not no do does should can may must api apis test tests testing
request requests response responses endpoint endpoints http""".split())


def tokenize(text: str) -> list[str]:
    tokens = []
    for token in _TOKEN.findall(text.lower()):
        if token in STOPWORDS or len(token) < 2:
            continue
        # A light suffix strip keeps "tokens"/"token" and "authorized"/"authorize" together.
        for suffix in ("ing", "ed", "es", "s"):
            if len(token) > len(suffix) + 3 and token.endswith(suffix):
                token = token[: -len(suffix)]
                break
        tokens.append(token)
    return tokens


class BM25Index:
    def __init__(self, documents: list[tuple[str, str, dict]], *, k1: float = 1.4, b: float = 0.75) -> None:
        """``documents`` are ``(id, text, metadata)`` triples."""
        self.k1, self.b = k1, b
        self.ids = [doc_id for doc_id, _, _ in documents]
        self.texts = {doc_id: text for doc_id, text, _ in documents}
        self.metadata = {doc_id: meta for doc_id, _, meta in documents}
        self.term_counts = {doc_id: Counter(tokenize(text)) for doc_id, text, _ in documents}
        self.lengths = {doc_id: sum(counts.values()) for doc_id, counts in self.term_counts.items()}
        self.average_length = (sum(self.lengths.values()) / len(self.lengths)) if self.lengths else 0.0
        frequency: Counter = Counter()
        for counts in self.term_counts.values():
            frequency.update(counts.keys())
        total = len(documents)
        self.idf = {term: math.log(1 + (total - df + 0.5) / (df + 0.5)) for term, df in frequency.items()}

    def score(self, query: str, doc_id: str) -> float:
        counts = self.term_counts.get(doc_id)
        if not counts:
            return 0.0
        length = self.lengths[doc_id]
        total = 0.0
        for term in set(tokenize(query)):
            tf = counts.get(term)
            if not tf:
                continue
            norm = tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * length / (self.average_length or 1)))
            total += self.idf.get(term, 0.0) * norm
        return total

    def search(self, query: str, k: int, predicate=None) -> list[tuple[str, float]]:
        scored = [(doc_id, self.score(query, doc_id)) for doc_id in self.ids
                  if predicate is None or predicate(self.metadata[doc_id])]
        scored = [item for item in scored if item[1] > 0]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:k]


def overlap_ratio(left: str, right: str) -> float:
    """Share of distinctive terms in ``left`` that also occur in ``right``."""
    left_terms, right_terms = set(tokenize(left)), set(tokenize(right))
    return len(left_terms & right_terms) / len(left_terms) if left_terms else 0.0
