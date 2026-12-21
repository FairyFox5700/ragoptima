"""Slice 4a: deterministic synthetic legal corpus and evaluation dataset (>=100 cases)."""

from ragoptima.datasets.model import Dataset, PartitionedDataset, quality_report
from ragoptima.synthetic.corpus import build_world


def test_world_has_at_least_100_cases_and_unique_ids():
    world = build_world(seed=7)
    cases = world.dataset.cases
    assert len(cases) >= 100
    assert len({c.id for c in cases}) == len(cases)
    assert len({c.question for c in cases}) == len(cases)


def test_world_is_deterministic_and_seed_sensitive():
    a = build_world(seed=7).dataset.content_hash
    b = build_world(seed=7).dataset.content_hash
    c = build_world(seed=8).dataset.content_hash
    assert a == b
    assert a != c


def test_partitions_cover_all_cases_without_overlap():
    ds = build_world(seed=7).dataset
    parts = ds.partitions
    assert set(parts) == {"train", "validation", "holdout"}
    all_ids = [i for p in parts.values() for i in p]
    assert len(all_ids) == len(set(all_ids)) == len(ds.cases)
    assert len(parts["train"]) >= 60 and len(parts["holdout"]) >= 30 and len(parts["validation"]) >= 15


def test_every_partition_contains_every_question_type():
    world = build_world(seed=7)
    cmap = world.dataset.case_map()
    types = {c.metadata["question_type"] for c in world.dataset.cases}
    assert {"specific_clause", "multi_section", "party_topic", "keyword_exact", "paraphrase", "unanswerable"} <= types
    for ids in world.dataset.partitions.values():
        assert {cmap[i].metadata["question_type"] for i in ids} == types


def test_dataset_passes_quality_checks_against_corpus():
    world = build_world(seed=7)
    rep = quality_report(
        Dataset(name="x", cases=list(world.dataset.cases)),
        known_document_ids={d.doc_id for d in world.documents},
    )
    errors = [i for i in rep.issues if i.severity == "error"]
    assert not errors, errors
    assert not any(i.kind == "category_imbalance" for i in rep.issues)


def test_unanswerable_cases_have_no_documents_and_abstention_answer():
    world = build_world(seed=7)
    un = [c for c in world.dataset.cases if c.metadata["question_type"] == "unanswerable"]
    assert len(un) >= 8
    assert all(not c.expected_document_ids for c in un)
    assert all(c.metadata["answerable"] is False for c in un)


def test_expected_answer_is_made_of_sentences_found_in_expected_documents():
    world = build_world(seed=7)
    docs = {d.doc_id: d for d in world.documents}
    for c in world.dataset.cases:
        if not c.expected_document_ids:
            continue
        corpus_text = " ".join(docs[i].text for i in c.expected_document_ids)
        assert c.reference_contexts
        for sentence in c.reference_contexts:
            assert sentence in corpus_text


def test_holdout_is_only_reachable_through_audited_accessor():
    ds = build_world(seed=7).dataset
    pd = PartitionedDataset(ds)
    assert len(pd.optimization_view().all_cases()) == len(ds.partitions["train"]) + len(
        ds.partitions["validation"]
    )
    assert pd.holdout_access_count == 0


def test_party_topic_questions_have_multiple_relevant_documents():
    world = build_world(seed=7)
    pt = [c for c in world.dataset.cases if c.metadata["question_type"] == "party_topic"]
    assert len(pt) >= 15
    assert sum(1 for c in pt if len(c.expected_document_ids) >= 2) >= len(pt) // 2


def test_documents_are_longer_than_the_baseline_chunk_size():
    """Otherwise chunk_size=1000 turns every document into one chunk and chunking/retrieval
    parameters would have no measurable effect."""
    world = build_world(seed=7)
    assert min(d.n_words for d in world.documents) >= 1800
    assert all(len(set(d.section_topics)) == 10 for d in world.documents)
