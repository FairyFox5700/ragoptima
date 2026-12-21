"""Pure metric functions. All functions return ``None`` when the metric is undefined
because required ground truth is missing (we never invent labels).

Retrieved lists are de-duplicated (first occurrence wins) before scoring so that returning
the same document twice cannot inflate a score.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence


def _dedupe(retrieved: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for doc in retrieved:
        if doc not in seen:
            seen.add(doc)
            out.append(doc)
    return out


def recall_at_k(retrieved: Sequence[str], relevant: set[str], k: int) -> float | None:
    """|relevant ∩ top-k| / |relevant|."""
    if not relevant:
        return None
    top = set(_dedupe(retrieved)[:k])
    return len(top & relevant) / len(relevant)


def precision_at_k(retrieved: Sequence[str], relevant: set[str], k: int) -> float | None:
    """|relevant ∩ top-k| / min(k, number retrieved). 0.0 when nothing was retrieved."""
    if not relevant:
        return None
    top = _dedupe(retrieved)[:k]
    if not top:
        return 0.0
    return sum(1 for d in top if d in relevant) / len(top)


def reciprocal_rank(retrieved: Sequence[str], relevant: set[str]) -> float | None:
    if not relevant:
        return None
    for rank, doc in enumerate(_dedupe(retrieved), start=1):
        if doc in relevant:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: Sequence[str], relevant: set[str], k: int) -> float | None:
    """Binary-relevance NDCG@k."""
    if not relevant:
        return None
    top = _dedupe(retrieved)[:k]
    dcg = sum(1.0 / math.log2(i + 1) for i, d in enumerate(top, start=1) if d in relevant)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(len(relevant), k) + 1))
    return dcg / ideal if ideal > 0 else 0.0


def hit_rate(retrieved: Sequence[str], relevant: set[str], k: int) -> float | None:
    if not relevant:
        return None
    return 1.0 if set(_dedupe(retrieved)[:k]) & relevant else 0.0


def context_precision(retrieved: Sequence[str], relevant: set[str]) -> float | None:
    """Rank-aware precision over the whole retrieved context: mean of precision@rank taken at
    each rank holding a relevant document (average precision over the context window)."""
    if not relevant:
        return None
    hits = 0
    total = 0.0
    for rank, doc in enumerate(_dedupe(retrieved), start=1):
        if doc in relevant:
            hits += 1
            total += hits / rank
    return total / hits if hits else 0.0


def context_recall(retrieved: Sequence[str], relevant: set[str]) -> float | None:
    """Fraction of relevant documents present anywhere in the retrieved context."""
    if not relevant:
        return None
    return len(set(retrieved) & relevant) / len(relevant)


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolation percentile (numpy default method), q in [0, 100]."""
    if not values:
        return None
    s = sorted(values)
    pos = (len(s) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return float(s[lo])
    return float(s[lo] + (s[hi] - s[lo]) * (pos - lo))


def mean_with_n(values: Iterable[float | None]) -> tuple[float | None, int]:
    """Mean over defined values plus the number of samples it was computed from."""
    xs = [v for v in values if v is not None]
    if not xs:
        return None, 0
    return sum(xs) / len(xs), len(xs)


def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def context_precision_text(chunks: Sequence[str], reference_contexts: Sequence[str]) -> float | None:
    """Fraction of retrieved chunks containing at least one reference-context passage.
    Chunk-level, so oversized chunks / excessive top-k that dilute context lower the score.
    Returns 0.0 when nothing was retrieved, None without reference contexts."""
    if not reference_contexts:
        return None
    if not chunks:
        return 0.0
    refs = [_norm_ws(r) for r in reference_contexts]
    useful = sum(1 for c in chunks if any(r in _norm_ws(c) for r in refs))
    return useful / len(chunks)


def context_recall_text(chunks: Sequence[str], reference_contexts: Sequence[str]) -> float | None:
    """Fraction of reference-context passages fully present in the retrieved chunks."""
    if not reference_contexts:
        return None
    blob = _norm_ws(" ".join(chunks))
    return sum(1 for r in reference_contexts if _norm_ws(r) in blob) / len(reference_contexts)
