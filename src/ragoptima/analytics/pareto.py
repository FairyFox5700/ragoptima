"""Pareto-dominance utilities (no weighting, no scalarization)."""

from __future__ import annotations

from collections.abc import Sequence

from ragoptima.optimization.objectives import Direction


def dominates(a: Sequence[float], b: Sequence[float], directions: Sequence[Direction]) -> bool:
    """True when ``a`` is at least as good as ``b`` everywhere and strictly better somewhere."""
    strictly = False
    for x, y, d in zip(a, b, directions, strict=True):
        if d == Direction.MAXIMIZE:
            if x < y:
                return False
            strictly |= x > y
        else:
            if x > y:
                return False
            strictly |= x < y
    return strictly


def pareto_front(points: Sequence[Sequence[float]], directions: Sequence[Direction]) -> list[int]:
    """Indices of non-dominated points (ties with identical vectors are all kept)."""
    return [
        i for i, p in enumerate(points)
        if not any(dominates(q, p, directions) for j, q in enumerate(points) if j != i)
    ]
