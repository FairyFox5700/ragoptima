"""Deterministic synthetic legal corpus + evaluation dataset.

EVERYTHING here is SIMULATED. Documents are template-generated contracts; no real legal text or
production measurements are involved. The same ``seed`` always yields byte-identical output.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from ragoptima.datasets.model import DatasetVersion, TestCase
from ragoptima.synthetic.text import ABSENT_TOPICS, TOPICS

DATASET_NAME = "synthetic-legal-v1"
SIMULATION_NOTICE = (
    "SIMULATED: synthetic documents, simulated retrieval/generation, simulated latency and cost. "
    "Not production measurements."
)

PARTY_NAMES = [
    "alder", "birch", "cedar", "dune", "elm", "fjord", "glen", "harbor", "iris", "juniper",
    "kestrel", "larch",
]
_PLACES = ["dublin", "lisbon", "vienna", "oslo", "madrid", "prague"]

# topic -> (key sentence 0 template, key sentence 1 template). {A},{B},{code},{n},{m}
_KEY_TEMPLATES: dict[str, tuple[str, str]] = {
    "termination": (
        "Under the {A} {B} agreement (ref {code}), either party may terminate the agreement on {n} days written notice.",
        "Termination for material breach takes effect after a cure period of {m} days.",
    ),
    "payment": (
        "Under the {A} {B} agreement (ref {code}), each invoice must be paid within {n} days of receipt.",
        "Late payment accrues interest at {m} percent per month.",
    ),
    "confidentiality": (
        "Under the {A} {B} agreement (ref {code}), the receiving party must keep all disclosed information confidential for {n} years.",
        "Confidential material must be returned or destroyed within {m} days of a written request.",
    ),
    "liability": (
        "Under the {A} {B} agreement (ref {code}), liability for damages is limited to {n} percent of annual fees.",
        "Neither party is liable for indirect damages above {m} thousand euros.",
    ),
    "indemnification": (
        "Under the {A} {B} agreement (ref {code}), the supplier will indemnify the customer against third-party claims up to {n} thousand euros.",
        "The indemnified party must give notice of a claim within {m} days to be indemnified.",
    ),
    "intellectual_property": (
        "Under the {A} {B} agreement (ref {code}), copyright in all deliverables remains with the supplier for {n} years after delivery.",
        "Each party retains its pre-existing patents and intellectual property rights for {m} years.",
    ),
    "force_majeure": (
        "Under the {A} {B} agreement (ref {code}), a force majeure event suspends obligations for up to {n} days.",
        "If an unforeseeable event continues beyond {m} days either party may exit without penalty.",
    ),
    "warranty": (
        "Under the {A} {B} agreement (ref {code}), the supplier warrants the deliverables against defects for {n} months.",
        "Defects reported within {m} days of discovery are repaired free of charge under the warranty.",
    ),
    "assignment": (
        "Under the {A} {B} agreement (ref {code}), neither party may assign or transfer the agreement without {n} days prior consent.",
        "Any assignment requires written notice to the other party within {m} days.",
    ),
    "governing_law": (
        "Under the {A} {B} agreement (ref {code}), the courts of {place} hold jurisdiction and disputes are heard within {n} days.",
        "Governing law applies to all disputes arising under the agreement within {m} months.",
    ),
}

_FILLERS = [
    "This {tw} section forms part of the entire agreement between the parties.",
    "Notices relating to {tw} must be sent in writing to the registered address.",
    "Amendments to the {tw} provisions require signature by both parties.",
    "The parties have reviewed the {tw} terms with their legal advisers.",
    "Nothing in the {tw} provisions limits any right that a party holds under applicable statute.",
    "A waiver of any {tw} requirement is effective only when given in writing and signed.",
    "The headings used for the {tw} clauses are for convenience and do not affect interpretation.",
    "Each party shall cooperate in good faith in the performance of the {tw} obligations described here.",
    "Records kept in connection with {tw} must be retained for the period required by law.",
    "If any {tw} provision is held unenforceable, the remaining provisions continue in full effect.",
    "The {tw} terms bind the successors and permitted representatives of each party.",
    "Any dispute about the scope of the {tw} section is first referred to senior management.",
    "Schedules attached to the {tw} section form an integral part of this agreement.",
    "Time is of the essence for every date mentioned in the {tw} section of this document.",
]

_SECTIONS_PER_DOC = 10  # every document covers every topic, in a document-specific order
_FILLERS_PER_SECTION = 12


@dataclass(frozen=True)
class SentenceRec:
    doc_id: str
    section: int
    topic: str
    text: str
    start: int  # word offsets within the document
    end: int
    is_key: bool


@dataclass(frozen=True)
class SyntheticDocument:
    doc_id: str
    title: str
    parties: tuple[str, str]
    sentences: tuple[SentenceRec, ...]
    section_topics: tuple[str, ...]
    section_codes: tuple[str, ...]

    @property
    def text(self) -> str:
        out: list[str] = []
        prev = -1
        for s in self.sentences:
            if s.section != prev and prev != -1:
                out.append("\n\n")
            elif out:
                out.append(" ")
            out.append(s.text)
            prev = s.section
        return "".join(out)

    @property
    def n_words(self) -> int:
        return self.sentences[-1].end

    def key_sentences(self, topic: str) -> list[SentenceRec]:
        return [s for s in self.sentences if s.topic == topic and s.is_key]


@dataclass(frozen=True)
class SyntheticWorld:
    seed: int
    documents: tuple[SyntheticDocument, ...]
    dataset: DatasetVersion
    notice: str = SIMULATION_NOTICE

    def document_map(self) -> dict[str, SyntheticDocument]:
        return {d.doc_id: d for d in self.documents}


def _build_document(idx: int, rng: random.Random, pair: tuple[str, str]) -> SyntheticDocument:
    doc_id = f"doc_{idx:03d}"
    topics = rng.sample(list(TOPICS), _SECTIONS_PER_DOC)
    sentences: list[SentenceRec] = []
    codes: list[str] = []
    cursor = 0
    for sec, topic in enumerate(topics):
        code = f"ref-{idx:02d}{sec:02d}"
        codes.append(code)
        words = TOPICS[topic][0]
        tw = rng.choice(words)
        k0, k1 = _KEY_TEMPLATES[topic]
        fmt = {
            "A": pair[0].capitalize(), "B": pair[1].capitalize(), "code": code,
            "n": rng.choice([10, 14, 21, 30, 45, 60, 90]), "m": rng.choice([5, 7, 12, 15, 20, 25]),
            "place": rng.choice(_PLACES).capitalize(), "tw": tw,
        }
        k1_text = k1.format(**fmt)
        k1_text = (
            "Further, in the {A} {B} agreement (ref {code}), ".format(**fmt)
            + k1_text[0].lower() + k1_text[1:]
        )
        texts = [k0.format(**fmt), k1_text]
        fillers = rng.sample(_FILLERS, _FILLERS_PER_SECTION)
        texts += [f.format(**fmt) for f in fillers]
        for j, t in enumerate(texts):
            n = len(t.split())
            sentences.append(SentenceRec(doc_id, sec, topic, t, cursor, cursor + n, j < 2))
            cursor += n
    return SyntheticDocument(
        doc_id=doc_id,
        title=f"{pair[0].capitalize()} {pair[1].capitalize()} services agreement",
        parties=pair,
        sentences=tuple(sentences),
        section_topics=tuple(topics),
        section_codes=tuple(codes),
    )


def _claims(doc: SyntheticDocument, topic: str) -> list[str]:
    return [s.text for s in doc.key_sentences(topic)]


def _mk_case(idx: int, qtype: str, question: str, docs: list[SyntheticDocument],
             topics: list[str], category: str, difficulty: str) -> TestCase:
    claims: list[str] = []
    for d, t in zip(docs, topics, strict=False):
        claims.extend(_claims(d, t))
    return TestCase(
        id=f"case_{idx:03d}",
        question=question,
        expected_answer=" ".join(claims),
        expected_document_ids=[d.doc_id for d in docs],
        reference_contexts=claims,
        expected_citations=[d.doc_id for d in docs],
        metadata={"category": category, "difficulty": difficulty, "question_type": qtype,
                  "answerable": True, "simulated": True},
        tags=sorted(set(topics)),
    )


def build_world(seed: int = 7, n_documents: int = 30) -> SyntheticWorld:
    rng = random.Random(seed)
    all_pairs = [(a, b) for i, a in enumerate(PARTY_NAMES) for b in PARTY_NAMES[i + 1:]]
    pairs = rng.sample(all_pairs, n_documents)
    docs = [_build_document(i, random.Random(seed * 1000 + i), p) for i, p in enumerate(pairs)]
    codes = {c: d for d in docs for c in d.section_codes}

    cases: list[TestCase] = []
    type_of: dict[str, str] = {}

    def add(case: TestCase) -> None:
        cases.append(case)
        type_of[case.id] = case.metadata["question_type"]

    def next_id() -> int:
        return len(cases)

    used: set[tuple[Any, ...]] = set()

    def pick_doc_topic() -> tuple[SyntheticDocument, str]:
        while True:
            d = rng.choice(docs)
            t = rng.choice(d.section_topics)
            return d, t

    def unique(key: tuple[Any, ...]) -> bool:
        if key in used:
            return False
        used.add(key)
        return True

    # specific_clause (30)
    while sum(1 for c in cases if c.metadata["question_type"] == "specific_clause") < 30:
        d, t = pick_doc_topic()
        if not unique(("sc", d.doc_id, t)):
            continue
        tw = rng.choice(TOPICS[t][0])
        q = f"What does the {d.parties[0].capitalize()} {d.parties[1].capitalize()} agreement say about {tw}?"
        add(_mk_case(next_id(), "specific_clause", q, [d], [t], "clause_lookup", "easy"))
    # multi_section (20): two topics, same document
    while sum(1 for c in cases if c.metadata["question_type"] == "multi_section") < 20:
        d = rng.choice(docs)
        t1, t2 = rng.sample(list(d.section_topics), 2)
        if not unique(("ms", d.doc_id, frozenset((t1, t2)))):
            continue
        w1, w2 = rng.choice(TOPICS[t1][0]), rng.choice(TOPICS[t2][0])
        q = (f"How do {w1} and {w2} work together under the "
             f"{d.parties[0].capitalize()} {d.parties[1].capitalize()} agreement?")
        add(_mk_case(next_id(), "multi_section", q, [d, d], [t1, t2], "synthesis", "hard"))
    # cross_document (20): same topic, two documents
    while sum(1 for c in cases if c.metadata["question_type"] == "cross_document") < 20:
        t = rng.choice(list(TOPICS))
        having = [d for d in docs if t in d.section_topics]
        d1, d2 = rng.sample(having, 2)
        if not unique(("cd", t, frozenset((d1.doc_id, d2.doc_id)))):
            continue
        tw = rng.choice(TOPICS[t][0])
        q = (f"Compare {tw} in the {d1.parties[0].capitalize()} {d1.parties[1].capitalize()} "
             f"agreement and the {d2.parties[0].capitalize()} {d2.parties[1].capitalize()} agreement.")
        add(_mk_case(next_id(), "cross_document", q, [d1, d2], [t, t], "synthesis", "hard"))
    # keyword_exact (20): clause reference code
    code_list = sorted(codes)
    rng.shuffle(code_list)
    for code in code_list[:20]:
        d = codes[code]
        sec = d.section_codes.index(code)
        t = d.section_topics[sec]
        unique(("kw", code))
        add(_mk_case(next_id(), "keyword_exact", f"What does clause {code} require?", [d], [t],
                     "clause_lookup", "medium"))
    # paraphrase (20): synonyms of the topic
    while sum(1 for c in cases if c.metadata["question_type"] == "paraphrase") < 20:
        d, t = pick_doc_topic()
        if not unique(("pp", d.doc_id, t)):
            continue
        syn = rng.choice(TOPICS[t][1])
        q = (f"What are the {syn} arrangements for the "
             f"{d.parties[0].capitalize()} {d.parties[1].capitalize()} agreement?")
        add(_mk_case(next_id(), "paraphrase", q, [d], [t], "clause_lookup", "medium"))
    # party_topic (20): topic asked across every agreement a party signed -> many relevant docs
    while sum(1 for c in cases if c.metadata["question_type"] == "party_topic") < 20:
        party = rng.choice(PARTY_NAMES)
        t = rng.choice(list(TOPICS))
        having = [d for d in docs if party in d.parties and t in d.section_topics]
        if len(having) < 2 or not unique(("pt", party, t)):
            continue
        tw = rng.choice(TOPICS[t][0])
        q = f"What do the {party.capitalize()} agreements say about {tw}?"
        add(_mk_case(next_id(), "party_topic", q, having, [t] * len(having), "multi_document",
                     "hard"))
    # unanswerable (15)
    absent = list(ABSENT_TOPICS)
    n_un = 0
    while n_un < 15:
        d = rng.choice(docs)
        a = rng.choice(absent)
        if not unique(("un", d.doc_id, a)):
            continue
        phrase = " ".join(ABSENT_TOPICS[a][:2]).replace("-", " ")
        q = (f"What is the {phrase} under the "
             f"{d.parties[0].capitalize()} {d.parties[1].capitalize()} agreement?")
        add(TestCase(
            id=f"case_{next_id():03d}", question=q, expected_answer=None,
            expected_document_ids=[], expected_citations=[],
            metadata={"category": "unanswerable", "difficulty": "hard",
                      "question_type": "unanswerable", "answerable": False, "simulated": True},
            tags=[a],
        ))
        n_un += 1

    # stratified partitions: every question type appears in every partition
    by_type: dict[str, list[str]] = {}
    for c in cases:
        by_type.setdefault(type_of[c.id], []).append(c.id)
    parts: dict[str, list[str]] = {"train": [], "validation": [], "holdout": []}
    prng = random.Random(seed + 991)
    for qtype in sorted(by_type):
        ids = list(by_type[qtype])
        prng.shuffle(ids)
        n = len(ids)
        n_hold = max(1, round(n * 0.25))
        n_val = max(1, round(n * 0.15))
        parts["holdout"] += ids[:n_hold]
        parts["validation"] += ids[n_hold:n_hold + n_val]
        parts["train"] += ids[n_hold + n_val:]
    for k in parts:
        parts[k].sort()
    dataset = DatasetVersion.create(DATASET_NAME, cases, parts)
    return SyntheticWorld(seed=seed, documents=tuple(docs), dataset=dataset)
