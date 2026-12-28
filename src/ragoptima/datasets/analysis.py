"""Dataset statistics and quality analysis for a frozen :class:`DatasetVersion`.

Everything returned here is aggregate: no per-case content of the holdout partition is exposed.
"""

from __future__ import annotations

from collections import Counter

from pydantic import BaseModel, Field

from ragoptima.datasets.leakage import NEAR_DUPLICATE_THRESHOLD, LeakageReport, detect_leakage
from ragoptima.datasets.model import (
    PARTITION_NAMES,
    Dataset,
    DatasetVersion,
    QualityIssue,
    QualityReport,
    TestCase,
    quality_report,
)

MIN_PARTITION_CASES = 10
MIN_QUESTION_WORDS = 3


class LabelCoverage(BaseModel):
    expected_answer: float
    expected_document_ids: float
    reference_contexts: float
    expected_citations: float
    answerable_flag: float
    unanswerable_share: float | None = None


class QuestionLengthStats(BaseModel):
    min_words: int
    mean_words: float
    max_words: int


class DatasetStatistics(BaseModel):
    name: str
    version: int
    content_hash: str
    n_cases: int
    partitions: dict[str, int]
    unassigned: int
    category_distribution: dict[str, int]
    category_by_partition: dict[str, dict[str, int]]
    tag_counts: dict[str, int]
    label_coverage: LabelCoverage
    question_length: QuestionLengthStats | None
    n_referenced_documents: int


class DatasetAnalysis(BaseModel):
    statistics: DatasetStatistics
    quality: QualityReport
    leakage: LeakageReport = Field(default_factory=LeakageReport)


def _share(n: int, total: int) -> float:
    return round(n / total, 4) if total else 0.0


def compute_statistics(version: DatasetVersion) -> DatasetStatistics:
    cases = version.cases
    n = len(cases)
    owner = {cid: p for p, ids in version.partitions.items() for cid in ids}
    cat = Counter(c.category for c in cases)
    by_part: dict[str, Counter[str]] = {p: Counter() for p in version.partitions}
    for c in cases:
        if c.id in owner:
            by_part[owner[c.id]][c.category] += 1
    tags = Counter(t for c in cases for t in c.tags)
    flagged = [c for c in cases if c.metadata.get("answerable") is not None]
    lengths = [len(c.question.split()) for c in cases]
    unanswerable = sum(1 for c in flagged if not c.metadata["answerable"])
    return DatasetStatistics(
        name=version.name, version=version.version, content_hash=version.content_hash,
        n_cases=n, partitions={p: len(version.partitions.get(p, ())) for p in PARTITION_NAMES},
        unassigned=sum(1 for c in cases if c.id not in owner),
        category_distribution=dict(cat),
        category_by_partition={p: dict(c) for p, c in by_part.items()},
        tag_counts=dict(tags.most_common()),
        label_coverage=LabelCoverage(
            expected_answer=_share(sum(1 for c in cases if c.expected_answer), n),
            expected_document_ids=_share(sum(1 for c in cases if c.expected_document_ids), n),
            reference_contexts=_share(sum(1 for c in cases if c.reference_contexts), n),
            expected_citations=_share(sum(1 for c in cases if c.expected_citations), n),
            answerable_flag=_share(len(flagged), n),
            unanswerable_share=_share(unanswerable, len(flagged)) if flagged else None),
        question_length=QuestionLengthStats(
            min_words=min(lengths), mean_words=round(sum(lengths) / n, 2), max_words=max(lengths))
        if n else None,
        n_referenced_documents=len({d for c in cases for d in c.expected_document_ids}),
    )


def analyze_dataset(
    version: DatasetVersion,
    *,
    known_document_ids: set[str] | None = None,
    near_threshold: float = NEAR_DUPLICATE_THRESHOLD,
    group_key: str | None = None,
    min_partition_cases: int = MIN_PARTITION_CASES,
) -> DatasetAnalysis:
    stats = compute_statistics(version)
    base = quality_report(Dataset(name=version.name, cases=list(version.cases)),
                          known_document_ids=known_document_ids)
    issues: list[QualityIssue] = list(base.issues)
    leak = detect_leakage(version.cases, version.partitions, near_threshold=near_threshold,
                          group_key=group_key)
    for f in leak.findings:
        kind = {"exact_duplicate": "cross_partition_leakage", "near_duplicate":
                "near_duplicate_question", "group_overlap": "group_leakage"}[f.kind]
        sev = "warning" if f.kind == "near_duplicate" else "error"
        issues.append(QualityIssue(kind=kind, severity=sev, case_ids=f.case_ids,
                                   message=f"{f.detail} ({', '.join(f.partitions)})"))
    if leak.near_duplicate_scan_skipped:
        issues.append(QualityIssue(kind="near_duplicate_question", severity="warning", message=(
            "near-duplicate scan skipped: dataset is too large for the built-in heuristic")))

    for p in ("train", "validation", "holdout"):
        n_p = len(version.partitions.get(p, ()))
        if p == "holdout" and n_p == 0:
            issues.append(QualityIssue(kind="missing_partition", severity="warning",
                                       message="no holdout partition: the final validation of a "
                                               "winning configuration would not be unbiased"))
        elif n_p == 0 and p == "train":
            issues.append(QualityIssue(kind="missing_partition", severity="error",
                                       message="no train partition: nothing to optimize on"))
        elif 0 < n_p < min_partition_cases:
            issues.append(QualityIssue(kind="small_partition", severity="warning", message=(
                f"{p} partition has only {n_p} case(s); metrics will be very noisy "
                f"(< {min_partition_cases})")))
    if stats.unassigned:
        issues.append(QualityIssue(kind="missing_partition", severity="warning", message=(
            f"{stats.unassigned} case(s) are not assigned to any partition and will never be used")))
    # category skew between partitions
    if stats.n_cases >= 20 and len(stats.category_distribution) > 1:
        for cat, total in stats.category_distribution.items():
            parts_with = [p for p, d in stats.category_by_partition.items() if d.get(cat)]
            if total >= 3 and len(stats.category_by_partition) > 1 and len(parts_with) == 1:
                issues.append(QualityIssue(kind="partition_category_skew", severity="warning",
                                           message=f"category {cat!r} appears in a single partition "
                                                   f"({parts_with[0]})"))
    short = [c.id for c in version.cases if len(c.question.split()) < MIN_QUESTION_WORDS]
    if short:
        issues.append(QualityIssue(kind="short_question", severity="warning", case_ids=short,
                                   message=f"questions shorter than {MIN_QUESTION_WORDS} words"))
    return DatasetAnalysis(
        statistics=stats,
        quality=QualityReport(n_cases=base.n_cases, category_distribution=base.category_distribution,
                              issues=issues),
        leakage=leak)


def cases_by_partition(version: DatasetVersion) -> dict[str, list[TestCase]]:
    m = version.case_map()
    return {p: [m[i] for i in ids] for p, ids in version.partitions.items()}


def redact_holdout(analysis: DatasetAnalysis, version: DatasetVersion) -> DatasetAnalysis:
    """Hide holdout case ids (not content - there is none here) from issues and findings."""
    hidden = set(version.partitions.get("holdout", ()))
    if not hidden:
        return analysis

    def clean(ids: list[str]) -> tuple[list[str], int]:
        keep = [i for i in ids if i not in hidden]
        return keep, len(ids) - len(keep)

    issues = []
    for i in analysis.quality.issues:
        keep, n = clean(i.case_ids)
        msg = i.message if not n else f"{i.message} [{n} holdout case id(s) hidden]"
        if n:
            msg = _mask_ids(msg, hidden)
        issues.append(i.model_copy(update={"case_ids": keep, "message": msg}))
    findings = []
    for f in analysis.leakage.findings:
        keep, n = clean(f.case_ids)
        findings.append(f.model_copy(update={"case_ids": keep, "detail": _mask_ids(f.detail, hidden)}))
    return DatasetAnalysis(
        statistics=analysis.statistics,
        quality=analysis.quality.model_copy(update={"issues": issues}),
        leakage=analysis.leakage.model_copy(update={"findings": findings}))


def _mask_ids(text: str, hidden: set[str]) -> str:
    for cid in hidden:
        if cid in text:
            text = text.replace(cid, "<holdout>")
    return text
