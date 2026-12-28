# Datasets

Implemented in `datasets/*`, `catalog/datasets.py`, `api/routers/datasets.py`; tested in
`tests/test_dataset_domain.py`, `tests/test_api_datasets.py`.

## Model

A *dataset* (name, description, tags) points at numbered *versions*. A version is the existing
immutable, content-hashed `DatasetVersion` (cases + `train`/`validation`/`holdout` partitions).
Editing never mutates: `POST /api/datasets/{id}/versions` creates version N+1; older versions stay
readable (`?version=`) and studies keep referencing the exact content they ran on. A dataset that was
used by a study cannot be deleted. The built-in `demo` dataset is read-only (duplicate it to edit).

## Import / export

`POST /api/datasets/import` with `{"name", "format": "csv|json|jsonl", "content": "<text>"}`
(content travels in the JSON body; there is no multipart upload). Limits: 10 MiB, 20,000 rows,
5,000-char questions, 20,000-char answers, 100 items per list field.

Column/field aliases: `id` (generated from the question hash if absent), `question|query|prompt`,
`expected_answer|answer|ground_truth`, `expected_document_ids|document_ids|doc_ids`,
`reference_contexts|contexts`, `expected_citations|citations`, `tags`, `category`,
`partition|split`, `metadata` (JSON), and any other column becomes metadata. List fields accept a JSON
array or `a|b` / `a;b`. `answerable` metadata is parsed as a boolean.

* Row problems are reported per row (`details.errors[] = {row, field, message}`); by default nothing
  is imported if any row is bad (`on_error="skip"` imports the valid rows and reports the skipped ones).
* A `partition` column must be set on every row or none.
* Export: `GET /api/datasets/{id}/export?format=json|jsonl|csv[&version=][&raw=true]`. CSV neutralises
  formula injection (`=`/`+`/`-`/`@` cells are prefixed with `'`, undone on import). Holdout is excluded
  unless `include_holdout=true&reason=...` (audited).

## Partitioning and leakage

* **Auto-partitioning** (`partitioning: "auto"`, default when the data has no partition column;
  `partition_spec: {ratios, seed, group_key, stratify_key}`): deterministic for a given seed,
  stratified by `category`, ratios default 60/15/25. Cases with the same normalised question, and
  cases sharing a `group_key` value, are one unit and are never split.
* **Explicit partitions** are checked: exact duplicate questions across partitions are always a
  `409 leakage_detected`; with `leakage.group_key` a group straddling partitions is too;
  near-duplicates (token Jaccard >= `near_duplicate_threshold`, default 0.9) follow
  `near_duplicate_policy`: `warn` (default, returned in `warnings`), `reject`, `ignore`.
* **Edits**: cases added without a partition inherit the partition of an identical, near-identical
  or same-group case, otherwise a seeded hash picks one by the ratios. Updates/moves that would
  create leakage are rejected. `repartition` re-splits the whole dataset and is audited.
* `GET /api/datasets/{id}/quality`: duplicates, missing ground truth, invalid document references (demo),
  imbalance, near-duplicate/cross-partition/group leakage, missing/small partitions, unassigned
  cases, category present in a single partition, very short questions. Holdout case ids are redacted.
* `GET /api/datasets/{id}/statistics`: partition counts, category/tag distributions (overall and per
  partition), label coverage, answerable/unanswerable share, question-length stats, referenced
  documents. Aggregate only.

Limitations: near-duplicate detection is lexical (it will not find paraphrases) and is skipped above
5,000 cases; there is no PII scan; `category`/`group_key` must exist in the data for stratification /
grouping to mean anything.

## Holdout protection

* Default case listing returns `train` + `validation` (+ unassigned) and reports how many holdout
  cases are hidden.
* `partition=holdout`, reading a single holdout case, or exporting holdout all need
  `reveal_holdout=true` **and** a `reason` (>= 5 chars); each is written to `catalog_audit_events`
  (`GET /api/audit?kind=dataset.holdout_revealed`, `manage` permission; separate from the platform's
  hash-chained `audit_events`, which additionally records the HTTP request itself). Without them: `403 holdout_protected`.
* `POST /api/baselines` refuses `partition=holdout`; the optimizer service keeps its separate
  one-time holdout access.
* The audit trail records *what* and *why*; with platform auth enabled the *who* is in the
  platform audit event for the same request (`audit_events`), but the catalog event itself has no actor.

Datasets are owned by the tenant that created them (names are unique per tenant; other tenants get
404; the built-in demo dataset is shared and read-only) - see [SECURITY.md](SECURITY.md) section 4.
Identical content imported by two tenants shares one immutable content row (by hash) but each
tenant only reaches it through its own dataset record, and "in use" checks only count the
tenant's own studies. A dataset version used as a study target needs cases in the `train`,
`validation` **and** `holdout` partitions. Related:
[API.md](API.md), [EVALUATION_GUIDE.md](EVALUATION_GUIDE.md), [CONNECTORS.md](CONNECTORS.md),
[FRONTEND.md](FRONTEND.md) (the Dataset Studio screen imports, browses and deletes datasets through these endpoints). An
imported dataset cannot yet be selected as the target of an optimization study.
