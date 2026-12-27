"""Partition-leakage detection beyond exact duplicates (heuristic near-duplicate matching)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, Field

from ragoptima.datasets.model import TestCase, normalize_question

_WORD = re.compile(r"[a-z0-9]+")
NEAR_DUPLICATE_THRESHOLD = 0.9
MAX_NEAR_DUPLICATE_CASES = 5000  # inverted-index scan is skipped (and reported) above this size


class LeakageFinding(BaseModel):
    kind: Literal["exact_duplicate", "near_duplicate", "group_overlap"]
    case_ids: list[str]
    partitions: list[str]
    similarity: float | None = None
    detail: str = ""


class LeakageReport(BaseModel):
    findings: list[LeakageFinding] = Field(default_factory=list)
    near_duplicate_scan_skipped: bool = False
    threshold: float = NEAR_DUPLICATE_THRESHOLD

    @property
    def clean(self) -> bool:
        return not self.findings

    def of_kind(self, kind: str) -> list[LeakageFinding]:
        return [f for f in self.findings if f.kind == kind]


def tokens(question: str) -> frozenset[str]:
    return frozenset(_WORD.findall(question.lower()))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def detect_leakage(
    cases: Sequence[TestCase],
    partitions: Mapping[str, Sequence[str]],
    *,
    near_threshold: float = NEAR_DUPLICATE_THRESHOLD,
    group_key: str | None = None,
) -> LeakageReport:
    """Find cases that leak information *across* partitions: exact duplicate questions,
    near-duplicates (token Jaccard >= ``near_threshold``) and - when ``group_key`` is given -
    groups (e.g. source documents) that straddle partitions. Within-partition duplicates are not
    leakage and are reported by the quality report instead."""
    by_id = {c.id: c for c in cases}
    owner = {cid: p for p, ids in partitions.items() for cid in ids if cid in by_id}
    report = LeakageReport(threshold=near_threshold)

    exact: dict[str, list[str]] = defaultdict(list)
    for cid in owner:
        exact[normalize_question(by_id[cid].question)].append(cid)
    exact_pairs: set[frozenset[str]] = set()
    for ids in exact.values():
        parts = sorted({owner[i] for i in ids})
        if len(parts) > 1:
            report.findings.append(LeakageFinding(
                kind="exact_duplicate", case_ids=sorted(ids), partitions=parts, similarity=1.0,
                detail="identical question text appears in several partitions"))
            exact_pairs.update(frozenset((a, b)) for a in ids for b in ids if a < b)

    if group_key is not None:
        groups: dict[str, list[str]] = defaultdict(list)
        for cid in owner:
            g = by_id[cid].metadata.get(group_key)
            if g is not None:
                groups[str(g)].append(cid)
        for g, ids in sorted(groups.items()):
            parts = sorted({owner[i] for i in ids})
            if len(parts) > 1:
                report.findings.append(LeakageFinding(
                    kind="group_overlap", case_ids=sorted(ids), partitions=parts,
                    detail=f"{group_key}={g!r} appears in partitions {parts}"))

    ids_all = sorted(owner)
    if len(ids_all) > MAX_NEAR_DUPLICATE_CASES:
        report.near_duplicate_scan_skipped = True
        return report
    toks = {cid: tokens(by_id[cid].question) for cid in ids_all}
    df = Counter(t for ts in toks.values() for t in ts)
    cap = max(25, int(0.05 * len(ids_all)))
    postings: dict[str, list[str]] = defaultdict(list)
    for cid in ids_all:
        for t in toks[cid]:
            if df[t] <= cap:
                postings[t].append(cid)
    seen: set[frozenset[str]] = set()
    for cid in ids_all:
        cand: Counter[str] = Counter()
        for t in toks[cid]:
            if df[t] <= cap:
                cand.update(o for o in postings[t] if o > cid)
        for other, shared in cand.items():
            if owner[other] == owner[cid]:
                continue
            pair = frozenset((cid, other))
            if pair in seen or pair in exact_pairs:
                continue
            seen.add(pair)
            if shared == 0:
                continue
            sim = jaccard(toks[cid], toks[other])
            if sim >= near_threshold:
                report.findings.append(LeakageFinding(
                    kind="near_duplicate", case_ids=sorted(pair),
                    partitions=sorted({owner[cid], owner[other]}), similarity=round(sim, 4),
                    detail="questions differ by only a few words"))
    return report
