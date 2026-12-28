"""Evaluation datasets: test cases, immutable versions, partition isolation, quality checks.

Leakage defence in depth:
1. ``DatasetVersion.create`` rejects overlapping partitions and (normalized) duplicate
   questions that straddle partitions.
2. ``PartitionedDataset.optimization_view()`` returns an object that *has no holdout accessor*;
   the optimizer/runner only ever receives that view.
3. Every holdout read goes through ``PartitionedDataset.holdout(reason=...)`` which is counted
   and auditable.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PARTITION_NAMES = ("train", "validation", "holdout")


class LeakageError(ValueError):
    """Raised when partitions would leak information between each other."""


def normalize_question(q: str) -> str:
    return re.sub(r"\s+", " ", q.strip().lower())


class TestCase(BaseModel):
    __test__ = False  # not a pytest test class

    model_config = ConfigDict(frozen=True)

    id: str
    question: str
    expected_answer: str | None = None
    expected_document_ids: list[str] = Field(default_factory=list)
    reference_contexts: list[str] = Field(default_factory=list)
    expected_citations: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)

    @field_validator("question")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("question must not be empty")
        return v

    @property
    def has_retrieval_ground_truth(self) -> bool:
        return bool(self.expected_document_ids)

    @property
    def category(self) -> str:
        return str(self.metadata.get("category", "uncategorized"))


class Dataset(BaseModel):
    """Mutable working copy; freeze it into a :class:`DatasetVersion` before use."""

    name: str
    cases: list[TestCase] = Field(default_factory=list)


class DatasetVersion(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    version: int = 1
    cases: tuple[TestCase, ...]
    partitions: dict[str, tuple[str, ...]]
    content_hash: str

    @classmethod
    def create(
        cls,
        name: str,
        cases: Sequence[TestCase],
        partitions: Mapping[str, Sequence[str]],
        version: int = 1,
    ) -> DatasetVersion:
        by_id: dict[str, TestCase] = {}
        for c in cases:
            if c.id in by_id:
                raise ValueError(f"duplicate case id {c.id}")
            by_id[c.id] = c
        owner: dict[str, str] = {}
        for pname, ids in partitions.items():
            if pname not in PARTITION_NAMES:
                raise ValueError(f"unknown partition name {pname!r}")
            for cid in ids:
                if cid not in by_id:
                    raise ValueError(f"unknown case id {cid!r} in partition {pname!r}")
                if cid in owner:
                    raise LeakageError(
                        f"case {cid} appears in both {owner[cid]!r} and {pname!r} partitions"
                    )
                owner[cid] = pname
        seen_q: dict[str, str] = {}
        for cid, pname in owner.items():
            key = normalize_question(by_id[cid].question)
            if key in seen_q and owner[seen_q[key]] != pname:
                raise LeakageError(
                    f"duplicate question across partitions: {seen_q[key]} "
                    f"({owner[seen_q[key]]}) and {cid} ({pname})"
                )
            seen_q.setdefault(key, cid)
        frozen_parts = {k: tuple(v) for k, v in sorted(partitions.items())}
        payload = {
            "name": name,
            "cases": [c.model_dump(mode="json") for c in cases],
            "partitions": {k: list(v) for k, v in frozen_parts.items()},
        }
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return cls(
            name=name,
            version=version,
            cases=tuple(cases),
            partitions=frozen_parts,
            content_hash=digest,
        )

    def case_map(self) -> dict[str, TestCase]:
        return {c.id: c for c in self.cases}


class OptimizationView:
    """What the optimizer and experiment runner may see: train + validation only."""

    def __init__(self, train: tuple[TestCase, ...], validation: tuple[TestCase, ...]) -> None:
        self._train = train
        self._validation = validation

    def train(self) -> tuple[TestCase, ...]:
        return self._train

    def validation(self) -> tuple[TestCase, ...]:
        return self._validation

    def all_cases(self) -> tuple[TestCase, ...]:
        return self._train + self._validation


class PartitionedDataset:
    def __init__(self, version: DatasetVersion) -> None:
        self.version = version
        self._map = version.case_map()
        self.holdout_access_count = 0
        self.holdout_access_log: list[str] = []

    def _get(self, part: str) -> tuple[TestCase, ...]:
        return tuple(self._map[i] for i in self.version.partitions.get(part, ()))

    def train(self) -> tuple[TestCase, ...]:
        return self._get("train")

    def validation(self) -> tuple[TestCase, ...]:
        return self._get("validation")

    def optimization_view(self) -> OptimizationView:
        return OptimizationView(self.train(), self.validation())

    def holdout(self, reason: str) -> tuple[TestCase, ...]:
        if not reason.strip():
            raise ValueError("a reason is required to access the holdout partition")
        self.holdout_access_count += 1
        self.holdout_access_log.append(reason)
        return self._get("holdout")


class QualityIssue(BaseModel):
    kind: Literal[
        "duplicate_question",
        "missing_ground_truth",
        "invalid_document_reference",
        "empty_input",
        "category_imbalance",
        "near_duplicate_question",
        "cross_partition_leakage",
        "group_leakage",
        "missing_partition",
        "small_partition",
        "partition_category_skew",
        "short_question",
    ]
    severity: Literal["error", "warning"]
    case_ids: list[str] = Field(default_factory=list)
    message: str


class QualityReport(BaseModel):
    n_cases: int
    category_distribution: dict[str, int]
    issues: list[QualityIssue]


def quality_report(dataset: Dataset, known_document_ids: set[str] | None = None) -> QualityReport:
    cases = dataset.cases
    issues: list[QualityIssue] = []
    groups: dict[str, list[str]] = {}
    for c in cases:
        groups.setdefault(normalize_question(c.question), []).append(c.id)
    for ids in groups.values():
        if len(ids) > 1:
            issues.append(QualityIssue(kind="duplicate_question", severity="error", case_ids=ids,
                                       message=f"duplicate question in cases {ids}"))
    missing = [c.id for c in cases if not c.expected_answer and not c.expected_document_ids]
    if missing:
        issues.append(QualityIssue(kind="missing_ground_truth", severity="warning",
                                   case_ids=missing,
                                   message="cases without expected answer or document ids"))
    if known_document_ids is not None:
        bad = [c.id for c in cases if set(c.expected_document_ids) - known_document_ids]
        if bad:
            issues.append(QualityIssue(kind="invalid_document_reference", severity="error",
                                       case_ids=bad,
                                       message="expected_document_ids reference unknown documents"))
    dist = Counter(c.category for c in cases)
    n = len(cases)
    if n >= 10 and len(dist) > 1:
        top_share = max(dist.values()) / n
        minority = [k for k, v in dist.items() if v / n < 0.10]
        if top_share > 0.8 or (len(dist) > 1 and minority):
            issues.append(QualityIssue(kind="category_imbalance", severity="warning",
                                       message=f"category distribution is imbalanced: {dict(dist)}"))
    return QualityReport(n_cases=n, category_distribution=dict(dist), issues=issues)
