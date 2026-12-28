"""Synthetic trial generators with *known* ground truth for analytics tests.

Trials are produced in the same shape the repository returns (``Repository.list_trials``), by
sampling the real configuration registry and evaluating an analytic response function - so the
analytics are tested against landscapes whose true drivers are known, independent of the (noisy)
simulated RAG pipeline.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np

from ragoptima.config.registry import ConfigurationRegistry, default_registry
from ragoptima.config.snapshot import hash_values
from ragoptima.optimization.objectives import ObjectiveSet

REG: ConfigurationRegistry = default_registry()
DEFAULT_PARAMS = ("top_k", "retrieval_strategy", "reranker_enabled", "chunk_size",
                  "temperature", "system_prompt_version", "abstention_threshold")

Response = Callable[[Mapping[str, Any]], Mapping[str, float]]


def _draw(rng: np.random.Generator, pid: str) -> Any:
    p = REG.get(pid)
    if p.type == "bool":
        return bool(rng.integers(0, 2))
    if p.type == "categorical":
        assert p.choices is not None
        return p.choices[int(rng.integers(0, len(p.choices)))]
    assert p.minimum is not None and p.maximum is not None
    step = p.step or 1
    n = int(round((p.maximum - p.minimum) / step))
    v = p.minimum + int(rng.integers(0, n + 1)) * step
    return int(v) if p.type == "int" else round(float(v), 10)


def sample_configs(n: int, seed: int, params: Sequence[str] = DEFAULT_PARAMS,
                   ) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    out: list[dict[str, Any]] = []
    while len(out) < n:
        cfg = dict(REG.defaults())
        for pid in params:
            cfg[pid] = _draw(rng, pid)
        cfg = REG.normalize(cfg)
        if REG.validate(cfg).valid:
            out.append(cfg)
    return out


def make_trials(fn: Response, n: int = 120, seed: int = 0, noise: float = 0.0,
                params: Sequence[str] = DEFAULT_PARAMS, score_metric: str = "quality",
                objectives: ObjectiveSet | None = None,
                configs: Sequence[Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Repository-shaped trial dicts. ``fn(config) -> metrics``; Multiplicative Gaussian ``noise`` (relative
    to each metric's own scale) is applied with a seeded generator. ``score`` is ``score_metric`` unless ``objectives`` is given."""
    rng = np.random.default_rng(seed + 10_000)
    cfgs = list(configs) if configs is not None else sample_configs(n, seed, params)
    trials: list[dict[str, Any]] = []
    for i, cfg in enumerate(cfgs):
        metrics = {k: float(v) * (1.0 + float(rng.normal(0, noise))) if noise else float(v)
                   for k, v in fn(cfg).items()}
        score = objectives.scalar_score(metrics) if objectives else metrics[score_metric]
        trials.append({
            "id": f"row-{i}", "study_id": "s", "number": i, "state": "complete",
            "config_id": None, "config": dict(cfg), "config_hash": hash_values(dict(cfg)),
            "partition": "train", "metrics": metrics, "score": score, "feasible": True,
            "violations": [], "cost": 0.01, "cached": False, "error": None,
            "created_at": "2026-01-01T00:00:00+00:00"})
    return trials


# ------------------------------------------------------------------------------ landscapes
def driver_landscape(cfg: Mapping[str, Any]) -> dict[str, float]:
    """Known truth: ``top_k`` (strong, monotone, saturating), ``retrieval_strategy`` (hybrid is
    best), ``reranker_enabled`` (small positive). ``chunk_size``, ``temperature``,
    ``system_prompt_version`` and ``abstention_threshold`` have NO effect. Cost rises with top_k
    and the reranker, creating a genuine quality/cost trade-off."""
    q = 0.30 + 0.025 * min(cfg["top_k"], 12)
    q += {"hybrid": 0.20, "dense": 0.08, "sparse": 0.0, "multi_query": 0.10}[cfg["retrieval_strategy"]]
    q += 0.06 if cfg["reranker_enabled"] else 0.0
    cost = 0.0005 * cfg["top_k"] + (0.003 if cfg["reranker_enabled"] else 0.0)
    return {"quality": q, "cost": cost, "latency": 400 + 60 * cfg["top_k"]}


def interaction_landscape(cfg: Mapping[str, Any]) -> dict[str, float]:
    """XOR-like truth: quality is high only when ``reranker_enabled`` agrees with "retrieval uses a
    dense+sparse/multi-query mix" (hybrid or multi_query). Because that group is exactly half of the
    strategies, each factor alone has ~zero marginal effect: the whole signal is the interaction."""
    on = bool(cfg["reranker_enabled"])
    mixed = cfg["retrieval_strategy"] in ("hybrid", "multi_query")
    return {"quality": 0.9 if on == mixed else 0.3}


def additive_landscape(cfg: Mapping[str, Any]) -> dict[str, float]:
    """Purely additive truth - no interactions exist."""
    return {"quality": 0.4 + 0.2 * bool(cfg["reranker_enabled"])
            + 0.2 * (cfg["retrieval_strategy"] == "hybrid")}


def constant_landscape(_cfg: Mapping[str, Any]) -> dict[str, float]:
    return {"quality": 0.5}
