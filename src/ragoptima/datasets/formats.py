"""CSV / JSON / JSONL import and export for evaluation datasets.

Imports are size- and row-limited and report problems per row (``RowError``) instead of failing
opaquely. Exports neutralise spreadsheet formula injection in CSV cells.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from ragoptima.datasets.model import PARTITION_NAMES, DatasetVersion, TestCase, normalize_question

DataFormat = Literal["json", "jsonl", "csv"]
MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_IMPORT_ROWS = 20_000
MAX_QUESTION_CHARS = 5_000
MAX_ANSWER_CHARS = 20_000
MAX_LIST_ITEMS = 100

_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("id", "case_id"),
    "question": ("question", "query", "prompt"),
    "expected_answer": ("expected_answer", "answer", "ground_truth", "reference_answer"),
    "expected_document_ids": ("expected_document_ids", "expected_documents", "document_ids",
                              "doc_ids"),
    "reference_contexts": ("reference_contexts", "contexts", "reference_context"),
    "expected_citations": ("expected_citations", "citations"),
    "tags": ("tags", "tag"),
    "partition": ("partition", "split"),
    "category": ("category",),
    "metadata": ("metadata",),
}
_LIST_FIELDS = {"expected_document_ids", "reference_contexts", "expected_citations", "tags"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


class RowError(BaseModel):
    row: int
    field: str | None = None
    message: str


class ParsedDataset(BaseModel):
    cases: list[TestCase] = Field(default_factory=list)
    partitions: dict[str, list[str]] | None = None
    errors: list[RowError] = Field(default_factory=list)
    n_rows: int = 0
    name: str | None = None
    description: str | None = None


class ImportFormatError(ValueError):
    """The payload cannot be parsed at all (bad encoding, too large, wrong shape)."""


def _canon(key: str) -> str | None:
    k = key.strip().lower()
    for canon, aliases in _ALIASES.items():
        if k in aliases:
            return canon
    return None


def _as_list(value: Any, field: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError:
                raise ValueError(f"{field}: invalid JSON list") from None
        else:
            sep = "|" if "|" in text else ";"
            value = [p.strip() for p in text.split(sep)] if sep in text or text else []
    if not isinstance(value, list):
        raise ValueError(f"{field}: expected a list")
    if len(value) > MAX_LIST_ITEMS:
        raise ValueError(f"{field}: more than {MAX_LIST_ITEMS} items")
    return [str(v) for v in value if v is not None and str(v) != ""]


def _record_to_case(rec: Mapping[str, Any], fallback_id: str) -> tuple[TestCase, str | None]:
    fields: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for k, v in rec.items():
        canon = _canon(str(k))
        if canon is None:
            if v not in (None, ""):
                extra[str(k)] = v
        elif canon not in fields or fields[canon] in (None, ""):
            fields[canon] = v
    q = fields.get("question")
    if not isinstance(q, str) or not q.strip():
        raise ValueError("question: required and must be non-empty text")
    if len(q) > MAX_QUESTION_CHARS:
        raise ValueError(f"question: longer than {MAX_QUESTION_CHARS} characters")
    ans = fields.get("expected_answer")
    if ans is not None and not isinstance(ans, str):
        raise ValueError("expected_answer: must be text")
    if ans is not None and len(ans) > MAX_ANSWER_CHARS:
        raise ValueError(f"expected_answer: longer than {MAX_ANSWER_CHARS} characters")
    meta: dict[str, Any] = {}
    raw_meta = fields.get("metadata")
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            raw_meta = json.loads(raw_meta)
        except json.JSONDecodeError:
            raise ValueError("metadata: invalid JSON object") from None
    if raw_meta not in (None, ""):
        if not isinstance(raw_meta, dict):
            raise ValueError("metadata: expected an object")
        meta.update(raw_meta)
    meta.update(extra)
    if fields.get("category") not in (None, ""):
        meta["category"] = str(fields["category"])
    if "answerable" in meta and isinstance(meta["answerable"], str):
        low = meta["answerable"].strip().lower()
        if low in ("true", "1", "yes"):
            meta["answerable"] = True
        elif low in ("false", "0", "no"):
            meta["answerable"] = False
        else:
            raise ValueError("answerable: expected true/false")
    cid = str(fields["id"]).strip() if fields.get("id") not in (None, "") else fallback_id
    part = fields.get("partition")
    part_s = str(part).strip().lower() if part not in (None, "") else None
    if part_s is not None and part_s not in PARTITION_NAMES:
        raise ValueError(f"partition: {part_s!r} is not one of {list(PARTITION_NAMES)}")
    case = TestCase(
        id=cid, question=q.strip(), expected_answer=ans if ans not in ("",) else None,
        expected_document_ids=_as_list(fields.get("expected_document_ids"), "expected_document_ids"),
        reference_contexts=_as_list(fields.get("reference_contexts"), "reference_contexts"),
        expected_citations=_as_list(fields.get("expected_citations"), "expected_citations"),
        tags=_as_list(fields.get("tags"), "tags"), metadata=meta)
    return case, part_s


def generated_id(question: str, taken: set[str]) -> str:
    base = "c_" + hashlib.sha256(normalize_question(question).encode()).hexdigest()[:12]
    cid, n = base, 1
    while cid in taken:
        n += 1
        cid = f"{base}-{n}"
    return cid


def _unneutralize(v: Any) -> Any:
    if isinstance(v, str) and len(v) > 1 and v[0] == "'" and v[1] in "=+-@\t\r":
        return v[1:]
    return v


def _records(text: str, fmt: DataFormat) -> tuple[list[tuple[int, Any]], dict[str, Any]]:
    head: dict[str, Any] = {}
    if fmt == "json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ImportFormatError(f"invalid JSON: {e}") from None
        if isinstance(data, dict):
            head = {k: v for k, v in data.items() if k != "cases"}
            data = data.get("cases")
        if not isinstance(data, list):
            raise ImportFormatError("JSON must be a list of cases or an object with a 'cases' list")
        return [(i + 1, r) for i, r in enumerate(data)], head
    if fmt == "jsonl":
        rows: list[tuple[int, Any]] = []
        for i, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rows.append((i, json.loads(line)))
            except json.JSONDecodeError as e:
                rows.append((i, ImportFormatError(f"invalid JSON on line {i}: {e.msg}")))
        return rows, head
    if fmt == "csv":
        try:
            reader = csv.DictReader(io.StringIO(text, newline=""))
            if reader.fieldnames is None:
                raise ImportFormatError("CSV has no header row")
            if not any(_canon(f or "") == "question" for f in reader.fieldnames):
                raise ImportFormatError("CSV needs a 'question' column (aliases: query, prompt)")
            return [(i + 2, {k: _unneutralize(v) for k, v in r.items()})
                    for i, r in enumerate(reader)], head
        except csv.Error as e:
            raise ImportFormatError(f"invalid CSV: {e}") from None
    raise ImportFormatError(f"unsupported format {fmt!r}; use json, jsonl or csv")


def parse_dataset(payload: str | bytes, fmt: DataFormat, *, max_bytes: int = MAX_IMPORT_BYTES,
                  max_rows: int = MAX_IMPORT_ROWS) -> ParsedDataset:
    raw = payload.encode() if isinstance(payload, str) else payload
    if len(raw) > max_bytes:
        raise ImportFormatError(f"payload exceeds the {max_bytes}-byte import limit")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportFormatError("payload is not valid UTF-8") from None
    rows, head = _records(text, fmt)
    if len(rows) > max_rows:
        raise ImportFormatError(f"{len(rows)} rows exceed the {max_rows}-row import limit")
    out = ParsedDataset(n_rows=len(rows), name=head.get("name"),
                        description=head.get("description"))
    taken: set[str] = set()
    parts: dict[str, list[str]] = defaultdict(list)
    any_partition = False
    for row_no, rec in rows:
        if isinstance(rec, ImportFormatError):
            out.errors.append(RowError(row=row_no, message=str(rec)))
            continue
        if not isinstance(rec, Mapping):
            out.errors.append(RowError(row=row_no, message="each row must be an object"))
            continue
        try:
            q = next((v for k, v in rec.items() if _canon(str(k)) == "question"), "")
            case, part = _record_to_case(rec, generated_id(str(q), taken))
        except (ValueError, ValidationError) as e:
            msg = str(e)
            fld = msg.split(":", 1)[0] if ":" in msg and " " not in msg.split(":", 1)[0] else None
            out.errors.append(RowError(row=row_no, field=fld, message=msg))
            continue
        if case.id in taken:
            out.errors.append(RowError(row=row_no, field="id", message=f"duplicate id {case.id!r}"))
            continue
        taken.add(case.id)
        out.cases.append(case)
        if part:
            any_partition = True
            parts[part].append(case.id)
    declared = head.get("partitions")
    if isinstance(declared, dict) and not any_partition:
        for p, ids in declared.items():
            if p in PARTITION_NAMES and isinstance(ids, list):
                parts[p].extend(str(i) for i in ids if str(i) in taken)
                any_partition = True
    if any_partition:
        assigned = {i for ids in parts.values() for i in ids}
        missing = [c.id for c in out.cases if c.id not in assigned]
        if missing:
            out.errors.append(RowError(row=0, field="partition", message=(
                f"{len(missing)} case(s) have no partition while others do, e.g. {missing[:3]}; "
                "set a partition on every row or on none (then use automatic partitioning)")))
        out.partitions = {p: ids for p, ids in parts.items() if ids}
    return out


# --- export ---------------------------------------------------------------------------


def _neutralize(v: str) -> str:
    return "\'" + v if v.startswith(_FORMULA_PREFIXES) else v


def export_dataset(version: DatasetVersion, fmt: DataFormat, *, description: str = "",
                   partitions: Iterable[str] | None = None) -> str:
    """Serialise ``version`` (only ``partitions`` when given). Round-trips through
    :func:`parse_dataset`."""
    wanted = set(partitions) if partitions is not None else None
    owner = {cid: p for p, ids in version.partitions.items() for cid in ids}
    cases = [c for c in version.cases if wanted is None or owner.get(c.id) in wanted]
    if fmt == "json":
        doc = {
            "name": version.name, "description": description, "version": version.version,
            "content_hash": version.content_hash,
            "partitions": {p: [i for i in ids if wanted is None or p in wanted]
                           for p, ids in version.partitions.items()
                           if wanted is None or p in wanted},
            "cases": [c.model_dump(mode="json") for c in cases],
        }
        return json.dumps(doc, indent=2, ensure_ascii=False)
    if fmt == "jsonl":
        return "\n".join(json.dumps({**c.model_dump(mode="json"), "partition": owner.get(c.id)},
                                    ensure_ascii=False) for c in cases) + ("\n" if cases else "")
    if fmt == "csv":
        buf = io.StringIO(newline="")
        cols = ["id", "question", "expected_answer", "expected_document_ids", "reference_contexts",
                "expected_citations", "tags", "category", "partition", "metadata"]
        w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for c in cases:
            meta = {k: v for k, v in c.metadata.items() if k != "category"}
            w.writerow({
                "id": _neutralize(c.id), "question": _neutralize(c.question),
                "expected_answer": _neutralize(c.expected_answer or ""),
                "expected_document_ids": json.dumps(c.expected_document_ids),
                "reference_contexts": json.dumps(c.reference_contexts, ensure_ascii=False),
                "expected_citations": json.dumps(c.expected_citations),
                "tags": json.dumps(c.tags), "category": _neutralize(str(c.metadata.get("category", ""))),
                "partition": owner.get(c.id, ""),
                "metadata": json.dumps(meta, ensure_ascii=False) if meta else "",
            })
        return buf.getvalue()
    raise ImportFormatError(f"unsupported format {fmt!r}; use json, jsonl or csv")
