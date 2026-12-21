"""SIMULATED RAG pipeline: real chunking / indexing / BM25 / pseudo-dense retrieval / reranking
and a rule-based "generator". Latency, tokens and "LLM behaviour" are simulated deterministically
(hash-seeded), so identical (config, query) pairs always give identical results. No network,
no paid API.

The performance landscape is *emergent* from real mechanics over a synthetic corpus, not a
hand-written formula of the config, and it has genuine trade-offs:

* small chunks -> higher context precision, but multi-section questions need a larger top_k;
* large chunks -> complete context, but diluted precision and many input tokens (cost, latency);
* BM25 is exact (good for clause codes / party names) but blind to synonyms; the pseudo-dense
  retriever collapses synonyms into concepts but is fuzzy on rare entities; hybrid combines both;
* a reranker re-scores the candidate pool with exact feature coverage (better ordering, extra
  latency/cost);
* the generator's prompt version, temperature and abstention threshold change faithfulness,
  hallucination and verbosity (cost).
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from ragoptima.synthetic.corpus import SentenceRec, SyntheticDocument, SyntheticWorld
from ragoptima.synthetic.text import CONCEPT_OF, TOPICS, concept, content_tokens

TOKENS_PER_WORD = 1.33
ENTITY_IDF_DAMPING = 0.5  # dense model is fuzzier on rare entities than BM25
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")
_TOPIC_WORDS: dict[str, tuple[str, ...]] = {t: w for t, (w, _s) in TOPICS.items()}

# prompt version -> behaviour profile (simulated LLM)
PROMPTS: dict[str, dict[str, float]] = {
    "v1": {"recall": 0.70, "junk": 0.45, "halluc": 0.12, "pad": 0.25, "overhead": 120},
    "v2": {"recall": 0.96, "junk": 0.08, "halluc": 0.03, "pad": 0.05, "overhead": 220},
    "v3": {"recall": 0.97, "junk": 0.05, "halluc": 0.02, "pad": 0.55, "overhead": 420},
}
EMBED_SIGMA = {"sim-embed-small": 0.045, "sim-embed-large": 0.012}
EMBED_LATENCY_MS = {"sim-embed-small": 8.0, "sim-embed-large": 20.0}


def unit(*parts: object) -> float:
    """Deterministic pseudo-random float in [0, 1) from the given parts."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc_id: str
    text: str
    n_words: int
    tokens: frozenset[str]
    concepts: frozenset[str]


@dataclass
class Index:
    key: str
    chunks: list[Chunk]
    tf: list[Counter[str]]
    lengths: list[int]
    df: Counter[str]
    avg_len: float
    dense_vecs: list[dict[str, float]]
    dense_idf: dict[str, float]
    postings: dict[str, list[tuple[int, int]]]  # token -> [(chunk index, term freq)]
    dense_postings: dict[str, list[tuple[int, float]]]  # concept -> [(chunk index, weight)]

    @property
    def max_chunk_words(self) -> int:
        return max(c.n_words for c in self.chunks)


# ------------------------------------------------------------------ chunking


def _pack(units: list[list[SentenceRec]], size: int, overlap: int,
          whole_units: bool) -> list[list[SentenceRec]]:
    """Greedy packing of sentence groups into chunks of <= ``size`` words."""
    chunks: list[list[SentenceRec]] = []
    cur: list[SentenceRec] = []
    cur_w = 0

    def words(ss: list[SentenceRec]) -> int:
        return sum(len(s.text.split()) for s in ss)

    def carry() -> list[SentenceRec]:
        out: list[SentenceRec] = []
        w = 0
        for s in reversed(cur):
            n = len(s.text.split())
            if w + n > overlap:
                break
            out.insert(0, s)
            w += n
        return out

    items: list[list[SentenceRec]] = []
    for u in units:
        if whole_units and words(u) <= size:
            items.append(u)
        else:
            items.extend([[s] for s in u])
    for item in items:
        w = words(item)
        if cur and cur_w + w > size:
            chunks.append(cur)
            c = carry() if overlap > 0 else []
            if c and words(c) + w > size:
                c = []
            cur, cur_w = list(c), words(c)
        cur.extend(item)
        cur_w += w
    if cur:
        chunks.append(cur)
    return chunks


def chunk_document(doc: SyntheticDocument, strategy: str, size: int, overlap: int) -> list[str]:
    if strategy == "fixed":
        words = doc.text.split()
        step = max(1, size - overlap)
        out: list[str] = []
        start = 0
        while start < len(words):
            out.append(" ".join(words[start:start + size]))
            if start + size >= len(words):
                break
            start += step
        return out
    sections: dict[int, list[SentenceRec]] = {}
    for s in doc.sentences:
        sections.setdefault(s.section, []).append(s)
    units = [sections[k] for k in sorted(sections)]
    if strategy == "recursive":
        groups = _pack(units, size, overlap, whole_units=True)
    elif strategy == "semantic":
        groups = []
        for u in units:
            if sum(len(s.text.split()) for s in u) <= size:
                groups.append(u)
            else:
                groups.extend(_pack([u], size, 0, whole_units=False))
    else:
        raise ValueError(f"unknown chunking strategy {strategy!r}")
    return [" ".join(s.text for s in g) for g in groups]


def build_index(world: SyntheticWorld, strategy: str, size: int, overlap: int,
                embedding_model: str, key: str) -> Index:
    chunks: list[Chunk] = []
    for doc in world.documents:
        for i, text in enumerate(chunk_document(doc, strategy, size, overlap)):
            toks = content_tokens(text)
            chunks.append(Chunk(
                chunk_id=f"{doc.doc_id}#c{i}", doc_id=doc.doc_id, text=text,
                n_words=len(text.split()), tokens=frozenset(toks),
                concepts=frozenset(concept(t) for t in toks),
            ))
    tf = [Counter(content_tokens(c.text)) for c in chunks]
    lengths = [sum(t.values()) for t in tf]
    df: Counter[str] = Counter()
    for t in tf:
        df.update(t.keys())
    n = len(chunks)
    cdf: Counter[str] = Counter()
    for c in chunks:
        cdf.update(c.concepts)
    dense_idf: dict[str, float] = {}
    for cpt, d in cdf.items():
        idf = math.log((n + 1) / (d + 0.5)) + 1.0
        dense_idf[cpt] = idf if cpt.startswith("concept:") else idf * ENTITY_IDF_DAMPING
    dense_vecs: list[dict[str, float]] = []
    for t in tf:
        counts: Counter[str] = Counter()
        for tok, cnt in t.items():
            counts[concept(tok)] += cnt
        vec = {k: (1 + math.log(v)) * dense_idf[k] for k, v in counts.items()}
        norm = math.sqrt(sum(x * x for x in vec.values())) or 1.0
        dense_vecs.append({k: x / norm for k, x in vec.items()})
    postings: dict[str, list[tuple[int, int]]] = {}
    for i, t in enumerate(tf):
        for tok, cnt in t.items():
            postings.setdefault(tok, []).append((i, cnt))
    dense_postings: dict[str, list[tuple[int, float]]] = {}
    for i, vec in enumerate(dense_vecs):
        for k, w in vec.items():
            dense_postings.setdefault(k, []).append((i, w))
    return Index(key=key, chunks=chunks, tf=tf, lengths=lengths, df=df,
                 avg_len=sum(lengths) / max(1, n), dense_vecs=dense_vecs, dense_idf=dense_idf,
                 postings=postings, dense_postings=dense_postings)


# ------------------------------------------------------------------ retrieval


def _bm25(index: Index, q_tokens: list[str]) -> list[float]:
    n = len(index.chunks)
    k1, b = 1.2, 0.75
    scores = [0.0] * n
    for tok in set(q_tokens):
        df = index.df.get(tok, 0)
        if df == 0:
            continue
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for i, f in index.postings.get(tok, ()):
            denom = f + k1 * (1 - b + b * index.lengths[i] / index.avg_len)
            scores[i] += idf * f * (k1 + 1) / denom
    return scores


def _dense(index: Index, q_tokens: list[str], model: str, query: str) -> list[float]:
    qc: Counter[str] = Counter(concept(t) for t in q_tokens)
    qvec = {k: (1 + math.log(v)) * index.dense_idf.get(k, 0.0) for k, v in qc.items()}
    norm = math.sqrt(sum(x * x for x in qvec.values())) or 1.0
    sigma = EMBED_SIGMA[model]
    dots = [0.0] * len(index.chunks)
    for k, w in qvec.items():
        for i, cw in index.dense_postings.get(k, ()):
            dots[i] += w * cw / norm
    # embedding noise only perturbs chunks with some semantic overlap (keeps queries fast)
    return [
        max(0.0, d + (unit("emb", model, query, index.chunks[i].chunk_id) * 2 - 1) * sigma)
        if d > 0 else 0.0
        for i, d in enumerate(dots)
    ]


def _norm(xs: list[float]) -> list[float]:
    m = max(xs) if xs else 0.0
    return [x / m for x in xs] if m > 0 else [0.0] * len(xs)


def _expand(q_tokens: list[str]) -> list[str]:
    out = list(q_tokens)
    for t in q_tokens:
        c = CONCEPT_OF.get(t)
        if c:
            out.extend(_TOPIC_WORDS[c.split(":", 1)[1]])
    return out


def query_features(q_tokens: list[str]) -> tuple[set[str], set[str]]:
    topics = {CONCEPT_OF[t] for t in q_tokens if t in CONCEPT_OF}
    entities = {t for t in q_tokens if t not in CONCEPT_OF}
    return topics, entities


def feature_weight(topics: set[str], entities: set[str]) -> float:
    return 2.0 * len(topics) + 1.0 * len(entities)


def feature_score(topics: set[str], entities: set[str], tokens: frozenset[str] | set[str],
                  concepts: frozenset[str] | set[str]) -> float:
    return 2.0 * len(topics & concepts) + 1.0 * len(entities & tokens)


# ------------------------------------------------------------------ generation


@dataclass
class Generation:
    answer: str
    abstained: bool
    citations: list[str]
    coverage: float
    input_tokens: int
    output_tokens: int
    sentences_used: int = 0
    fabricated: bool = False


@dataclass
class PipelineResult:
    chunks: list[tuple[Chunk, float]]
    generation: Generation
    latency_breakdown: dict[str, float]
    billable: dict[str, float]
    metadata: dict[str, object] = field(default_factory=dict)


def _split_sentences(text: str) -> list[str]:
    return [s for s in _SENT_SPLIT.split(text.strip()) if s]


def generate(query: str, q_tokens: list[str], context: list[tuple[Chunk, float]],
             cfg: dict[str, object], all_doc_ids: list[str]) -> Generation:
    topics, entities = query_features(q_tokens)
    total_w = feature_weight(topics, entities)
    prompt = PROMPTS[str(cfg["system_prompt_version"])]
    temp = float(cfg["temperature"])  # type: ignore[arg-type]
    max_out = int(cfg["max_output_tokens"])  # type: ignore[call-overload]
    threshold = float(cfg["abstention_threshold"])  # type: ignore[arg-type]
    ver = str(cfg["system_prompt_version"])

    ctx_words = sum(c.n_words for c, _ in context)
    input_tokens = int(prompt["overhead"] + len(query.split()) * TOKENS_PER_WORD
                       + ctx_words * TOKENS_PER_WORD)

    u_tokens = set().union(*(c.tokens for c, _ in context)) if context else set()
    u_concepts = set().union(*(c.concepts for c, _ in context)) if context else set()
    coverage = feature_score(topics, entities, u_tokens, u_concepts) / total_w if total_w else 0.0

    def abstain(reason: str) -> Generation:
        return Generation(
            answer="The provided context does not contain enough information to answer.",
            abstained=True, citations=[], coverage=coverage,
            input_tokens=input_tokens, output_tokens=14,
        )

    if coverage < threshold:
        return abstain("below_threshold")

    # candidate sentences from context, de-duplicated (overlapping chunks repeat sentences)
    seen: set[str] = set()
    sents: list[tuple[str, str, float, int]] = []  # text, doc_id, score, order
    order = 0
    for chunk, _ in context:
        for s in _split_sentences(chunk.text):
            key = " ".join(s.split())
            if key in seen:
                continue
            seen.add(key)
            toks = content_tokens(s)
            sc = feature_score(topics, entities, set(toks), {concept(t) for t in toks})
            sents.append((key, chunk.doc_id, sc, order))
            order += 1
    best = max((s[2] for s in sents), default=0.0)

    p_h = prompt["halluc"] + 0.3 * temp + (0.4 if coverage < 0.6 else 0.0)
    p_h = min(0.95, p_h)
    fabricate = unit("fab", query, ver, temp) < p_h

    if best <= 0 and not fabricate:
        return abstain("no_evidence")

    selected = [s for s in sorted(sents, key=lambda s: (-s[2], s[3]))
                if best > 0 and s[2] >= 0.75 * best]
    kept = [s for s in selected
            if unit("keep", query, ver, temp, s[0]) < prompt["recall"] - 0.15 * temp]
    junk_pool = sorted((s for s in sents if s[2] < 0.75 * best or best <= 0), key=lambda s: s[3])
    if junk_pool and unit("junk", query, ver, temp) < prompt["junk"]:
        kept.append(junk_pool[int(unit("junkpick", query) * len(junk_pool))])

    # output budget: truncate once the cap is hit
    out_tokens = 0
    final: list[tuple[str, str]] = []
    for text, doc_id, _sc, _o in kept:
        t = int(len(text.split()) * TOKENS_PER_WORD)
        if out_tokens + t > max_out:
            break
        final.append((text, doc_id))
        out_tokens += t

    citations = sorted({d for _t, d in final})
    fabricated = False
    if fabricate:
        n = 3 + int(unit("fabn", query) * 90)
        text = f"The agreement also provides a binding period of {n} days under standard terms."
        final.append((text, ""))
        out_tokens += int(len(text.split()) * TOKENS_PER_WORD)
        fabricated = True
        if unit("fabcite", query) < 0.5:
            retrieved = {c.doc_id for c, _ in context}
            others = [d for d in all_doc_ids if d not in retrieved]
            if others:
                citations.append(others[int(unit("fabdoc", query) * len(others))])
        citations = sorted(set(citations))

    if not final:
        return abstain("nothing_selected")

    pad = int(prompt["pad"] * max(0, max_out - out_tokens))
    return Generation(
        answer=" ".join(t for t, _ in final), abstained=False, citations=citations,
        coverage=coverage, input_tokens=input_tokens, output_tokens=out_tokens + pad,
        sentences_used=len(final), fabricated=fabricated,
    )


# ------------------------------------------------------------------ orchestration


class SyntheticPipeline:
    def __init__(self, world: SyntheticWorld) -> None:
        self.world = world
        self._indexes: dict[str, Index] = {}
        self._doc_ids = [d.doc_id for d in world.documents]

    @staticmethod
    def index_key(cfg: dict[str, object]) -> str:
        parts = [cfg["chunking_strategy"], cfg["chunk_size"], cfg["chunk_overlap"],
                 cfg["embedding_model"]]
        return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16]

    def get_index(self, cfg: dict[str, object]) -> Index:
        key = self.index_key(cfg)
        if key not in self._indexes:
            self._indexes[key] = build_index(
                self.world, str(cfg["chunking_strategy"]), int(cfg["chunk_size"]),  # type: ignore[call-overload]
                int(cfg["chunk_overlap"]), str(cfg["embedding_model"]), key,  # type: ignore[call-overload]
            )
        return self._indexes[key]

    def run(self, query: str, cfg: dict[str, object]) -> PipelineResult:
        index = self.get_index(cfg)
        model = str(cfg["embedding_model"])
        strategy = str(cfg["retrieval_strategy"])
        q_tokens = content_tokens(query)
        rerank = bool(cfg["reranker_enabled"])
        top_k = int(cfg["top_k"])  # type: ignore[call-overload]
        pool = int(cfg["reranker_candidate_pool"]) if rerank else top_k  # type: ignore[call-overload]
        n_embed_calls = 1
        extra_in = extra_out = 0

        if strategy == "dense":
            scores = _dense(index, q_tokens, model, query)
        elif strategy == "sparse":
            scores = _norm(_bm25(index, q_tokens))
        elif strategy == "hybrid":
            w = float(cfg["bm25_weight"])  # type: ignore[arg-type]
            scores = [w * a + (1 - w) * b for a, b in zip(
                _norm(_bm25(index, q_tokens)), _norm(_dense(index, q_tokens, model, query)),
                strict=True)]
        elif strategy == "multi_query":
            n_embed_calls = 3
            extra_in, extra_out = 120, 60  # query-rewrite LLM call
            scores = [0.5 * a + 0.5 * b for a, b in zip(
                _norm(_bm25(index, _expand(q_tokens))),
                _norm(_dense(index, q_tokens, model, query)), strict=True)]
        else:
            raise ValueError(f"unknown retrieval strategy {strategy!r}")

        order = sorted(range(len(scores)), key=lambda i: (-scores[i], index.chunks[i].chunk_id))
        cand = [(index.chunks[i], scores[i]) for i in order[:pool]]

        if rerank:
            topics, entities = query_features(q_tokens)
            tw = feature_weight(topics, entities) or 1.0
            rescored = []
            for c, _s in cand:
                s = feature_score(topics, entities, c.tokens, c.concepts) / tw
                s += (unit("rr", query, c.chunk_id) * 2 - 1) * 0.02
                rescored.append((c, s))
            cand = sorted(rescored, key=lambda x: (-x[1], x[0].chunk_id))
        context = cand[:top_k]

        gen = generate(query, q_tokens, context, cfg, self._doc_ids)
        gen.input_tokens += extra_in
        gen.output_tokens += extra_out

        jitter = 0.95 + 0.10 * unit("lat", query, self.index_key(cfg), cfg["top_k"])
        lat = {
            "embedding": EMBED_LATENCY_MS[model] * n_embed_calls,
            "retrieval": 4.0 + 0.02 * len(index.chunks) + (2.0 if strategy != "dense" else 0.0),
            "rerank": (12.0 + 1.5 * pool) if rerank else 0.0,
            "generation": 150.0 + 4.5 * gen.output_tokens + 0.15 * gen.input_tokens,
        }
        lat = {k: v * jitter for k, v in lat.items()}
        billable = {
            "embedding_tokens": len(query.split()) * TOKENS_PER_WORD * n_embed_calls,
            "rerank_candidates": float(pool) if rerank else 0.0,
            "llm_input_tokens": float(gen.input_tokens),
            "llm_output_tokens": float(gen.output_tokens),
        }
        return PipelineResult(
            chunks=context, generation=gen, latency_breakdown=lat, billable=billable,
            metadata={"index_key": index.key, "coverage": gen.coverage,
                      "fabricated": gen.fabricated},
        )
