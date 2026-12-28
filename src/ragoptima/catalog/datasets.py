"""Dataset service: CRUD, import/export, immutable versions, duplication, statistics, quality and
partition-leakage protection.

Leakage and holdout rules enforced here:

* exact duplicate questions across partitions are always rejected (``LeakageDetectedError``);
* near-duplicates across partitions are warnings by default and can be made hard errors;
* with a ``group_key`` (e.g. the source document) a group straddling partitions is rejected;
* automatic partitioning keeps duplicates/groups together by construction, and newly added cases
  inherit the partition of any duplicate / near-duplicate / same-group case;
* holdout case *content* (listing, single case, export) is never returned unless the caller sets
  ``reveal_holdout`` together with a written ``reason``; every reveal is written to the audit log.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ragoptima.catalog.errors import (
    ConflictError,
    ForbiddenError,
    InUseError,
    LeakageDetectedError,
    NotFoundError,
    ReadOnlyError,
    ValidationFailedError,
)
from ragoptima.catalog.pagination import PageParams, page_of
from ragoptima.datasets.analysis import (
    DatasetAnalysis,
    analyze_dataset,
    compute_statistics,
    redact_holdout,
)
from ragoptima.datasets.formats import (
    DataFormat,
    ImportFormatError,
    ParsedDataset,
    RowError,
    export_dataset,
    generated_id,
    parse_dataset,
)
from ragoptima.datasets.leakage import NEAR_DUPLICATE_THRESHOLD, detect_leakage, jaccard, tokens
from ragoptima.datasets.model import (
    PARTITION_NAMES,
    DatasetVersion,
    LeakageError,
    TestCase,
    normalize_question,
)
from ragoptima.datasets.partition import PartitionSpec, auto_partition
from ragoptima.persistence.catalog_repo import (
    CatalogRepository,
    DuplicateNameError,
    InvalidSortError,
)
from ragoptima.persistence.repository import Repository
from ragoptima.synthetic.corpus import SIMULATION_NOTICE

DEMO_DATASET_ID = "demo"
MAX_CASES_PER_VERSION = 50_000
MIN_REASON_CHARS = 5
CASE_SORT = ("id", "question", "category", "partition")

NearPolicy = Literal["reject", "warn", "ignore"]


class LeakageOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    near_duplicate_policy: NearPolicy = "warn"
    near_duplicate_threshold: float = Field(default=NEAR_DUPLICATE_THRESHOLD, gt=0.3, le=1.0)
    group_key: str | None = None


class CaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    question: str | None = None
    expected_answer: str | None = None
    expected_document_ids: list[str] | None = None
    reference_contexts: list[str] | None = None
    expected_citations: list[str] | None = None
    tags: list[str] | None = None
    metadata: dict[str, Any] | None = None


class VersionChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    add_cases: list[dict[str, Any]] = Field(default_factory=list)
    update_cases: list[CaseUpdate] = Field(default_factory=list)
    remove_case_ids: list[str] = Field(default_factory=list)
    move_cases: dict[str, str] = Field(default_factory=dict)
    partition_spec: PartitionSpec | None = None  # used to place added cases without a partition
    repartition: PartitionSpec | None = None  # re-split the WHOLE dataset (explicit, audited)
    leakage: LeakageOptions = Field(default_factory=LeakageOptions)
    note: str = ""


def _hash_pick(seed: int, key: str, spec: PartitionSpec) -> str:
    h = int(hashlib.sha256(f"{seed}|{key}".encode()).hexdigest()[:12], 16) / float(16**12)
    acc = 0.0
    for p in PARTITION_NAMES:
        acc += spec.ratios.as_dict()[p]
        if h < acc and spec.ratios.as_dict()[p] > 0:
            return p
    return "train"


class DatasetService:
    def __init__(self, repo: Repository, catalog: CatalogRepository,
                 known_documents: Mapping[str, set[str]] | None = None) -> None:
        self.repo = repo
        self.catalog = catalog
        self.known_documents = dict(known_documents or {})

    # ------------------------------------------------------------------ helpers
    def ensure_demo(self, version: DatasetVersion, known_document_ids: set[str]) -> None:
        self.repo.save_dataset_version(version)
        self.known_documents[DEMO_DATASET_ID] = known_document_ids
        try:
            self.catalog.get_dataset(DEMO_DATASET_ID)
        except KeyError:
            try:
                self.catalog.create_dataset(
                    name="demo-synthetic-legal",
                    description="Synthetic legal QA dataset (SIMULATED).",
                    tags=["demo", "synthetic"], content_hash=version.content_hash,
                    source="builtin", builtin=True, dataset_id=DEMO_DATASET_ID)
            except DuplicateNameError:
                pass  # another process seeded it first

    def _meta(self, dataset_id: str) -> dict[str, Any]:
        try:
            return self.catalog.get_dataset(dataset_id)
        except KeyError:
            raise NotFoundError(f"dataset {dataset_id!r} not found") from None

    def load_version(self, dataset_id: str, version: int | None = None) -> DatasetVersion:
        self._meta(dataset_id)
        try:
            n, key = self.catalog.get_dataset_version_key(dataset_id, version)
        except KeyError:
            raise NotFoundError(f"dataset {dataset_id!r} version {version} not found") from None
        return self.repo.get_dataset_version(key).model_copy(update={"version": n})

    def _writable(self, dataset_id: str) -> dict[str, Any]:
        meta = self._meta(dataset_id)
        if meta["builtin"]:
            raise ReadOnlyError("the built-in demo dataset is read-only; duplicate it to edit")
        return meta

    @staticmethod
    def _leakage_error(e: LeakageError) -> LeakageDetectedError:
        return LeakageDetectedError(str(e), details={"kind": "exact_duplicate_or_overlap"})

    def _enforce_leakage(self, version: DatasetVersion, opts: LeakageOptions) -> list[str]:
        """Raise on hard leakage; return warnings for soft findings."""
        rep = detect_leakage(version.cases, version.partitions,
                             near_threshold=opts.near_duplicate_threshold, group_key=opts.group_key)
        hard = [f for f in rep.findings if f.kind in ("exact_duplicate", "group_overlap")]
        if opts.near_duplicate_policy == "reject":
            hard += [f for f in rep.findings if f.kind == "near_duplicate"]
        if hard:
            raise LeakageDetectedError(
                f"{len(hard)} partition leakage finding(s); first: {hard[0].detail} "
                f"(cases {hard[0].case_ids[:4]})",
                details={"findings": [f.model_dump() for f in hard[:20]],
                         "total_findings": len(hard)})
        if opts.near_duplicate_policy == "ignore":
            return []
        return [f"near-duplicate questions across partitions: {f.case_ids} (similarity "
                f"{f.similarity})" for f in rep.findings if f.kind == "near_duplicate"][:20]

    def _summary(self, version: DatasetVersion, dataset_id: str) -> dict[str, Any]:
        an = analyze_dataset(version, known_document_ids=self.known_documents.get(dataset_id))
        sev: dict[str, int] = {}
        for i in an.quality.issues:
            sev[i.severity] = sev.get(i.severity, 0) + 1
        return {"n_cases": len(version.cases),
                "partitions": {p: len(ids) for p, ids in version.partitions.items()},
                "issues": sev}

    # ------------------------------------------------------------------ create / import
    def create_from_parsed(
        self, *, name: str, description: str, tags: list[str], parsed: ParsedDataset,
        partitioning: Literal["auto", "from_data"] | None = None,
        partition_spec: PartitionSpec | None = None, leakage: LeakageOptions | None = None,
        on_error: Literal["reject", "skip"] = "reject", source: str = "api",
    ) -> dict[str, Any]:
        leakage = leakage or LeakageOptions()
        if parsed.errors and on_error == "reject":
            raise ValidationFailedError(
                f"{len(parsed.errors)} invalid row(s); nothing was imported", code="import_failed",
                details={"errors": [e.model_dump() for e in parsed.errors[:100]],
                         "total_errors": len(parsed.errors), "n_rows": parsed.n_rows})
        cases = parsed.cases
        if not cases:
            raise ValidationFailedError("no valid cases to import", code="import_failed",
                                        details={"errors": [e.model_dump() for e in parsed.errors[:100]]})
        if len(cases) > MAX_CASES_PER_VERSION:
            raise ValidationFailedError(f"more than {MAX_CASES_PER_VERSION} cases", code="too_large")
        mode = partitioning or ("from_data" if parsed.partitions else "auto")
        if mode == "from_data" and not parsed.partitions:
            raise ValidationFailedError("partitioning=from_data but the data has no partition "
                                        "column", code="invalid_partitioning")
        if mode == "from_data":
            assert parsed.partitions is not None
            kept = {c.id for c in cases}
            parts = {p: [i for i in ids if i in kept] for p, ids in parsed.partitions.items()}
            assigned = {i for ids in parts.values() for i in ids}
            if any(c.id not in assigned for c in cases):  # only possible with skipped rows
                raise ValidationFailedError("some cases have no partition after skipping invalid "
                                            "rows", code="invalid_partitioning")
        else:
            spec = partition_spec or PartitionSpec(group_key=leakage.group_key)
            if leakage.group_key and spec.group_key is None:
                spec = spec.model_copy(update={"group_key": leakage.group_key})
            parts = auto_partition(cases, spec)
        warnings: list[str] = []
        try:
            version = DatasetVersion.create(name, cases, parts, version=1)
        except LeakageError as e:
            raise self._leakage_error(e) from None
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_dataset") from None
        warnings += self._enforce_leakage(version, leakage)
        self.repo.save_dataset_version(version)
        try:
            meta = self.catalog.create_dataset(name=name, description=description, tags=tags,
                                               content_hash=version.content_hash, source=source)
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        return {**meta, "summary": self._summary(version, meta["id"]), "warnings": warnings,
                "skipped_rows": len(parsed.errors),
                "row_errors": [e.model_dump() for e in parsed.errors[:100]]}

    def create(self, *, name: str, description: str = "", tags: list[str] | None = None,
               cases: list[dict[str, Any]], partitioning: Literal["auto", "from_data"] | None = None,
               partition_spec: PartitionSpec | None = None, leakage: LeakageOptions | None = None,
               on_error: Literal["reject", "skip"] = "reject") -> dict[str, Any]:
        import json

        parsed = parse_dataset(json.dumps({"cases": cases}), "json")
        return self.create_from_parsed(name=name, description=description, tags=tags or [],
                                       parsed=parsed, partitioning=partitioning,
                                       partition_spec=partition_spec, leakage=leakage,
                                       on_error=on_error, source="api")

    def import_text(self, *, name: str, description: str = "", tags: list[str] | None = None,
                    fmt: DataFormat, content: str, **kw: Any) -> dict[str, Any]:
        try:
            parsed = parse_dataset(content, fmt)
        except ImportFormatError as e:
            raise ValidationFailedError(str(e), code="invalid_document") from None
        return self.create_from_parsed(name=name, description=description, tags=tags or [],
                                       parsed=parsed, source=f"import:{fmt}", **kw)

    # ------------------------------------------------------------------ read
    def get(self, dataset_id: str) -> dict[str, Any]:
        meta = self._meta(dataset_id)
        version = self.load_version(dataset_id)
        return {**meta, "summary": self._summary(version, dataset_id)}

    def list_page(self, params: PageParams, *, q: str | None = None, tag: str | None = None,
             builtin: bool | None = None) -> dict[str, Any]:
        try:
            items, total = self.catalog.list_datasets(
                q=q, tag=tag, builtin=builtin, sort=params.sort or "updated_at",
                desc=(params.order == "desc") if params.sort else True, limit=params.limit,
                offset=params.offset)
        except InvalidSortError as e:
            raise ValidationFailedError(str(e), code="invalid_sort",
                                        details={"allowed": e.allowed}) from None
        return page_of(items, total, params, params.sort or "updated_at")

    def versions(self, dataset_id: str) -> list[dict[str, Any]]:
        self._meta(dataset_id)
        return self.catalog.list_dataset_versions(dataset_id)

    def update_meta(self, dataset_id: str, *, name: str | None = None,
                    description: str | None = None, tags: list[str] | None = None) -> dict[str, Any]:
        self._writable(dataset_id)
        try:
            self.catalog.update_dataset_meta(dataset_id, name=name, description=description, tags=tags)
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        return self.get(dataset_id)

    def delete(self, dataset_id: str) -> None:
        self._writable(dataset_id)
        studies = self.catalog.dataset_studies(dataset_id)
        if studies:
            raise InUseError("dataset was used by optimization studies and cannot be deleted "
                             "(results must stay reproducible)",
                             details={"study_ids": studies[:20], "n_studies": len(studies)})
        self.catalog.delete_dataset(dataset_id)
        self.catalog.record_audit("dataset.deleted", "dataset", dataset_id)

    # ------------------------------------------------------------------ statistics / quality
    def statistics(self, dataset_id: str, version: int | None = None) -> dict[str, Any]:
        v = self.load_version(dataset_id, version)
        meta = self._meta(dataset_id)
        out: dict[str, Any] = {
            "dataset_id": dataset_id, "name": meta["name"], "simulated": meta["builtin"],
            **compute_statistics(v).model_dump(),
            "quality": {k: val for k, val in self.quality(dataset_id, v.version).items()
                        if k in ("n_cases", "category_distribution", "issues", "n_errors", "n_warnings")}}
        known = self.known_documents.get(dataset_id)
        if known is not None:
            out["n_documents"] = len(known)
        if meta["builtin"]:
            out["notice"] = SIMULATION_NOTICE
        return out

    def quality(self, dataset_id: str, version: int | None = None, *,
                near_threshold: float = NEAR_DUPLICATE_THRESHOLD,
                group_key: str | None = None) -> dict[str, Any]:
        v = self.load_version(dataset_id, version)
        an: DatasetAnalysis = analyze_dataset(
            v, known_document_ids=self.known_documents.get(dataset_id),
            near_threshold=near_threshold, group_key=group_key)
        red = redact_holdout(an, v)
        errors = sum(1 for i in red.quality.issues if i.severity == "error")
        return {"dataset_id": dataset_id, "version": v.version, "n_cases": red.quality.n_cases,
                "category_distribution": red.quality.category_distribution,
                "issues": [i.model_dump() for i in red.quality.issues],
                "n_errors": errors, "n_warnings": len(red.quality.issues) - errors,
                "leakage": {"clean": red.leakage.clean,
                            "near_duplicate_scan_skipped": red.leakage.near_duplicate_scan_skipped,
                            "threshold": red.leakage.threshold,
                            "findings": [f.model_dump() for f in red.leakage.findings]},
                "holdout_ids_hidden": True}

    # ------------------------------------------------------------------ cases
    def _reveal_check(self, dataset_id: str, reveal: bool, reason: str | None, what: str) -> None:
        if not reveal:
            raise ForbiddenError(
                f"{what} the holdout partition requires reveal_holdout=true and a reason; the "
                "holdout must stay untouched until final validation", code="holdout_protected")
        if not reason or len(reason.strip()) < MIN_REASON_CHARS:
            raise ForbiddenError(f"a reason of at least {MIN_REASON_CHARS} characters is required "
                                 "to reveal holdout cases", code="holdout_protected")
        self.catalog.record_audit("dataset.holdout_revealed", "dataset", dataset_id,
                                  reason=reason.strip(), detail={"action": what})

    @staticmethod
    def _case_view(c: TestCase, partition: str | None) -> dict[str, Any]:
        d = c.model_dump(mode="json")
        d["partition"] = partition
        return d

    def list_cases(self, dataset_id: str, params: PageParams, *, version: int | None = None,
                   partition: str | None = None, category: str | None = None,
                   tag: str | None = None, q: str | None = None,
                   has_expected_answer: bool | None = None, has_document_labels: bool | None = None,
                   reveal_holdout: bool = False, reason: str | None = None) -> dict[str, Any]:
        v = self.load_version(dataset_id, version)
        if partition is not None and partition not in (*PARTITION_NAMES, "unassigned"):
            raise ValidationFailedError(f"unknown partition {partition!r}", code="invalid_filter")
        if partition == "holdout":
            self._reveal_check(dataset_id, reveal_holdout, reason, "listing cases of")
        owner = {cid: p for p, ids in v.partitions.items() for cid in ids}
        allowed: set[str | None] = {partition} if partition else {"train", "validation", None}
        if partition == "unassigned":
            allowed = {None}
        rows = [(c, owner.get(c.id)) for c in v.cases if owner.get(c.id) in allowed]
        if category:
            rows = [r for r in rows if r[0].category == category]
        if tag:
            rows = [r for r in rows if tag in r[0].tags]
        if q:
            ql = q.lower()
            rows = [r for r in rows if ql in r[0].question.lower()
                    or ql in (r[0].expected_answer or "").lower()]
        if has_expected_answer is not None:
            rows = [r for r in rows if bool(r[0].expected_answer) == has_expected_answer]
        if has_document_labels is not None:
            rows = [r for r in rows if bool(r[0].expected_document_ids) == has_document_labels]
        key = params.sort or "id"
        keys = {"id": lambda r: r[0].id, "question": lambda r: r[0].question.lower(),
                "category": lambda r: (r[0].category, r[0].id), "partition": lambda r: (r[1] or "", r[0].id)}
        if key not in keys:
            raise ValidationFailedError(f"cannot sort by {key!r}; choose from {sorted(CASE_SORT)}",
                                        code="invalid_sort", details={"allowed": sorted(CASE_SORT)})
        rows.sort(key=keys[key], reverse=params.order == "desc")
        page = rows[params.offset:params.offset + params.limit]
        out = page_of([self._case_view(c, p) for c, p in page], len(rows), params, key)
        out["version"] = v.version
        out["holdout_hidden"] = partition != "holdout"
        out["n_holdout_cases_hidden"] = len(v.partitions.get("holdout", ())) if partition != "holdout" else 0
        return out

    def get_case(self, dataset_id: str, case_id: str, *, version: int | None = None,
                 reveal_holdout: bool = False, reason: str | None = None) -> dict[str, Any]:
        v = self.load_version(dataset_id, version)
        case = v.case_map().get(case_id)
        owner = {cid: p for p, ids in v.partitions.items() for cid in ids}
        if case is None:
            raise NotFoundError(f"case {case_id!r} not found")
        part = owner.get(case_id)
        if part == "holdout":
            self._reveal_check(dataset_id, reveal_holdout, reason, "reading a case of")
        return self._case_view(case, part)

    # ------------------------------------------------------------------ versions (edits)
    def _inherit_partition(self, existing: Sequence[TestCase], owner: dict[str, str],
                           case: TestCase, opts: LeakageOptions, spec: PartitionSpec) -> str:
        nq = normalize_question(case.question)
        toks = tokens(case.question)
        best: tuple[float, str] | None = None
        for c in existing:
            p = owner.get(c.id)
            if p is None:
                continue
            if normalize_question(c.question) == nq:
                return p
            if opts.group_key and case.metadata.get(opts.group_key) is not None \
                    and c.metadata.get(opts.group_key) == case.metadata[opts.group_key]:
                return p
            sim = jaccard(toks, tokens(c.question))
            if sim >= opts.near_duplicate_threshold and (best is None or sim > best[0]):
                best = (sim, p)
        if best is not None:
            return best[1]
        return _hash_pick(spec.seed, case.id, spec)

    def new_version(self, dataset_id: str, changes: VersionChanges) -> dict[str, Any]:
        self._writable(dataset_id)
        base = self.load_version(dataset_id)
        meta = self._meta(dataset_id)
        cases = {c.id: c for c in base.cases}
        owner = {cid: p for p, ids in base.partitions.items() for cid in ids}
        errors: list[str] = []

        for cid in changes.remove_case_ids:
            if cid not in cases:
                errors.append(f"remove: unknown case {cid!r}")
            else:
                del cases[cid]
                owner.pop(cid, None)
        for up in changes.update_cases:
            cur = cases.get(up.id)
            if cur is None:
                errors.append(f"update: unknown case {up.id!r}")
                continue
            patch = up.model_dump(exclude_unset=True, exclude={"id"})
            if "question" in patch and (patch["question"] is None or not patch["question"].strip()):
                errors.append(f"update {up.id}: question must not be empty")
                continue
            try:
                cases[up.id] = TestCase.model_validate({**cur.model_dump(), **patch})
            except ValidationError as e:
                errors.append(f"update {up.id}: {e.errors()[0]['msg']}")
        for cid, part in changes.move_cases.items():
            if cid not in cases:
                errors.append(f"move: unknown case {cid!r}")
            elif part not in PARTITION_NAMES:
                errors.append(f"move {cid}: unknown partition {part!r}")
            else:
                owner[cid] = part
        if errors:
            raise ValidationFailedError("; ".join(errors[:10]), code="invalid_changes",
                                        details={"errors": errors})

        if changes.add_cases:
            import json

            parsed = parse_dataset(json.dumps({"cases": changes.add_cases}), "json")
            taken = set(cases)
            fixed: list[TestCase] = []
            for c in parsed.cases:
                if c.id in taken:  # generated ids may collide with existing ones
                    if any(r.get("id") == c.id for r in changes.add_cases if isinstance(r, dict)):
                        parsed.errors.append(RowError(row=0, field="id",
                                                      message=f"case id {c.id!r} already exists"))
                        continue
                    c = c.model_copy(update={"id": generated_id(c.question, taken)})
                taken.add(c.id)
                fixed.append(c)
            if parsed.errors:
                raise ValidationFailedError(
                    f"{len(parsed.errors)} invalid added case(s)", code="invalid_changes",
                    details={"errors": [e.model_dump() for e in parsed.errors[:100]]})
            spec = changes.partition_spec or PartitionSpec()
            explicit = parsed.partitions or {}
            explicit_owner = {i: p for p, ids in explicit.items() for i in ids}
            existing_cases = list(cases.values())
            for c in fixed:
                owner[c.id] = (explicit_owner.get(c.id) if c.id in explicit_owner else None) or \
                    self._inherit_partition(existing_cases, owner, c, changes.leakage, spec)
                cases[c.id] = c
                existing_cases.append(c)

        if changes.repartition is not None:
            owner = {}
            parts = auto_partition(list(cases.values()), changes.repartition)
            for p, ids in parts.items():
                for i in ids:
                    owner[i] = p
        if not cases:
            raise ValidationFailedError("a dataset needs at least one case", code="invalid_changes")
        if len(cases) > MAX_CASES_PER_VERSION:
            raise ValidationFailedError(f"more than {MAX_CASES_PER_VERSION} cases", code="too_large")

        ordered = list(cases.values())
        parts_out: dict[str, list[str]] = {}
        for c in ordered:
            if c.id in owner:
                parts_out.setdefault(owner[c.id], []).append(c.id)
        new_no = meta["current_version"] + 1
        try:
            new = DatasetVersion.create(base.name, ordered, parts_out, version=new_no)
        except LeakageError as e:
            raise self._leakage_error(e) from None
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_changes") from None
        if new.content_hash == base.content_hash:
            raise ConflictError("the changes produce identical content; no new version created",
                                code="no_change")
        warnings = self._enforce_leakage(new, changes.leakage)
        self.repo.save_dataset_version(new)
        n = self.catalog.add_dataset_version(dataset_id, content_hash=new.content_hash,
                                             source="edit", note=changes.note)
        if changes.repartition is not None:
            self.catalog.record_audit("dataset.repartitioned", "dataset", dataset_id,
                                      reason=changes.note,
                                      detail={"from_version": base.version, "to_version": n})
        return {**self.get(dataset_id), "version": n, "warnings": warnings,
                "diff": {"added": len(set(cases) - {c.id for c in base.cases}),
                         "removed": len({c.id for c in base.cases} - set(cases)),
                         "base_version": base.version}}

    # ------------------------------------------------------------------ duplicate / export
    def duplicate(self, dataset_id: str, *, name: str, description: str | None = None,
                  tags: list[str] | None = None, version: int | None = None) -> dict[str, Any]:
        src_meta = self._meta(dataset_id)
        v = self.load_version(dataset_id, version)
        try:
            new = DatasetVersion.create(name, list(v.cases), {p: list(i) for p, i in v.partitions.items()},
                                        version=1)
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_dataset") from None
        self.repo.save_dataset_version(new)
        try:
            meta = self.catalog.create_dataset(
                name=name, description=description if description is not None else src_meta["description"],
                tags=tags if tags is not None else [t for t in src_meta["tags"] if t != "demo"],
                content_hash=new.content_hash, source="duplicate",
                note=f"duplicated from {dataset_id} v{v.version}", source_dataset_id=dataset_id,
                source_version=v.version)
        except DuplicateNameError as e:
            raise ConflictError(str(e), code="duplicate_name") from None
        return {**meta, "summary": self._summary(new, meta["id"])}

    def export(self, dataset_id: str, fmt: DataFormat, *, version: int | None = None,
               include_holdout: bool = False, reason: str | None = None) -> str:
        v = self.load_version(dataset_id, version)
        parts = ["train", "validation"]
        if include_holdout:
            self._reveal_check(dataset_id, True, reason, "exporting")
            parts.append("holdout")
        meta = self._meta(dataset_id)
        text = export_dataset(v, fmt, description=meta["description"], partitions=parts)
        return text
