"""Shared tokenisation and the concept lexicon used by the synthetic world.

The lexicon is what makes "dense" retrieval semantically different from "sparse" retrieval in
the simulation: dense embeddings map synonyms of a legal topic to one concept vector, BM25 only
matches exact tokens.
"""

from __future__ import annotations

import re
from functools import lru_cache

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

STOPWORDS = frozenset(
    """a an and are as at be by for from has have how in is it its of on or that the their this
    to under what which who whose will with within may must shall any each per not no than then
    these those such into upon over between other when where whether does do did can could would
    should about after before also both either more most only own same so some very summarize
    describe explain work together say require requires compare arrangements""".split()
)

# topic -> (words used in the documents, synonyms used only in paraphrased questions)
TOPICS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "termination": (("terminate", "termination", "terminated"), ("end", "cancel", "cancellation", "discontinue")),
    "payment": (("payment", "pay", "invoice", "invoices"), ("remuneration", "fees", "settle", "billing")),
    "confidentiality": (("confidential", "confidentiality", "disclose"), ("secrecy", "nondisclosure", "private", "undisclosed")),
    "liability": (("liability", "liable", "damages"), ("responsibility", "accountable", "losses", "exposure")),
    "indemnification": (("indemnify", "indemnification", "indemnified"), ("reimburse", "hold-harmless", "recoup", "restitution")),
    "intellectual_property": (("intellectual", "copyright", "patent", "patents"), ("ownership", "inventions", "creations", "authorship")),
    "force_majeure": (("force", "majeure", "unforeseeable"), ("disaster", "extraordinary", "uncontrollable", "calamity")),
    "warranty": (("warranty", "warrants", "defects"), ("guarantee", "assurance", "faults", "flaws")),
    "assignment": (("assign", "assignment", "transfer"), ("delegate", "novation", "handover", "reassign")),
    "governing_law": (("governing", "jurisdiction", "courts"), ("venue", "applicable-law", "forum", "tribunals")),
}

# Topics that never occur in the corpus: used to build unanswerable questions.
ABSENT_TOPICS: dict[str, tuple[str, ...]] = {
    "data_localisation": ("data", "localisation", "penalty"),
    "export_licensing": ("export", "licensing", "customs"),
    "tax_withholding": ("tax", "withholding", "rate"),
    "arbitration_seat": ("arbitration", "seat", "venue-city"),
    "insurance_coverage": ("insurance", "coverage", "premium"),
    "non_compete": ("non-compete", "radius", "restriction"),
}

CONCEPT_OF: dict[str, str] = {}
for _topic, (_doc_words, _syns) in TOPICS.items():
    for _w in (*_doc_words, *_syns):
        CONCEPT_OF[_w] = f"concept:{_topic}"


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


@lru_cache(maxsize=200_000)
def _content_tokens_cached(text: str) -> tuple[str, ...]:
    return tuple(t for t in tokenize(text) if t not in STOPWORDS)


def content_tokens(text: str) -> list[str]:
    # cached: the same sentences are re-tokenised across thousands of simulated queries
    return list(_content_tokens_cached(text))


def concept(token: str) -> str:
    """Canonical concept for a token (synonyms collapse; unknown tokens map to themselves)."""
    return CONCEPT_OF.get(token, token)


def word_count(text: str) -> int:
    return len(tokenize(text))
