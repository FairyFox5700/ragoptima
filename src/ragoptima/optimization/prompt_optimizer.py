"""Prompt-optimization extension seam.

Configuration search (``engine.py``) treats the system prompt as one categorical parameter
(``system_prompt_version``). This module is the seam for *prompt* optimizers that propose or rank
prompt candidates themselves:

* :class:`VersionedPromptSelector` - built in, deterministic, no extra dependency: shortlist
  candidates on *train*, choose among the shortlist on *validation*.
* :class:`DSPyPromptOptimizer` - optional (``pip install ragoptima[dspy]``). **This milestone ships
  the seam only**: without the extra, or without an injected compile bridge, it reports itself as
  unavailable and ``optimize`` raises :class:`PromptOptimizerUnavailable`. Nothing here claims a
  DSPy integration that was not run.

Holdout isolation: optimizers receive an ``evaluate(candidate, partition)`` callable and may only
ask for ``"train"`` or ``"validation"``. Any other partition (including ``"holdout"``) raises
``ValueError`` in the guard that wraps the callable - the holdout is structurally unreachable.
"""

from __future__ import annotations

import importlib.util
import math
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from ragoptima.optimization.objectives import ObjectiveSet

Partition = Literal["train", "validation"]
ALLOWED_PARTITIONS = ("train", "validation")
EvaluateFn = Callable[["PromptCandidate", Partition], Mapping[str, float | None]]
CompileBridge = Callable[[Sequence["PromptCandidate"], EvaluateFn, ObjectiveSet], str | None]


class PromptOptimizerUnavailable(RuntimeError):
    """The requested optimizer needs an optional dependency / bridge that is not present."""


class PartitionViolation(ValueError):
    """An optimizer asked for a partition it may not see (e.g. the holdout)."""


class PromptCandidate(BaseModel):
    id: str = Field(min_length=1)
    text: str | None = None  # free-text candidate; None => ``id`` is a registered prompt version


class PromptEvaluation(BaseModel):
    candidate_id: str
    partition: str
    metrics: dict[str, float | None] = Field(default_factory=dict)
    score: float | None = None
    feasible: bool = False
    excluded_reason: str | None = None


class PromptOptimizationResult(BaseModel):
    optimizer: str
    selected_candidate_id: str | None
    selected_on: Literal["validation", "none"] = "validation"
    evaluations: list[PromptEvaluation]
    notes: list[str] = Field(default_factory=list)
    simulated_note: str | None = None


class Availability(BaseModel):
    available: bool
    reason: str | None = None
    install_hint: str = ""


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _guard(evaluate: EvaluateFn) -> EvaluateFn:
    def guarded(candidate: PromptCandidate, partition: Partition) -> Mapping[str, float | None]:
        if partition not in ALLOWED_PARTITIONS:
            raise PartitionViolation(
                f"prompt optimizers may only evaluate on {ALLOWED_PARTITIONS}; "
                f"partition {partition!r} (holdout) is not accessible")
        return evaluate(candidate, partition)
    return guarded


def _validate_candidates(candidates: Sequence[PromptCandidate]) -> None:
    if not candidates:
        raise ValueError("at least one prompt candidate is required")
    ids = [c.id for c in candidates]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate prompt candidate ids: {sorted({i for i in ids if ids.count(i) > 1})}")


class PromptOptimizer(ABC):
    name: str
    description: str
    requires_extra: str | None = None

    @abstractmethod
    def availability(self) -> Availability: ...

    @abstractmethod
    def optimize(self, candidates: Sequence[PromptCandidate], evaluate: EvaluateFn,
                 objectives: ObjectiveSet,
                 partitions: tuple[Partition, Partition] = ("train", "validation"),
                 ) -> PromptOptimizationResult: ...


def _score_candidate(cand: PromptCandidate, partition: Partition, evaluate: EvaluateFn,
                     objectives: ObjectiveSet) -> PromptEvaluation:
    try:
        raw = evaluate(cand, partition)
    except PartitionViolation:
        raise  # a leakage attempt must surface, never be swallowed as a "failed candidate"
    except Exception as e:  # noqa: BLE001 - a failing backend excludes the candidate only
        return PromptEvaluation(candidate_id=cand.id, partition=partition,
                                excluded_reason=f"evaluation failed: {e}")
    metrics = {k: (float(v) if v is not None and math.isfinite(v) else None) for k, v in raw.items()}
    missing = [o.metric for o in objectives.objectives if metrics.get(o.metric) is None]
    if missing:
        return PromptEvaluation(candidate_id=cand.id, partition=partition, metrics=metrics,
                                excluded_reason="missing objective metric(s): " + ", ".join(missing))
    cres = objectives.check_constraints(metrics)
    if not cres.feasible:
        return PromptEvaluation(candidate_id=cand.id, partition=partition, metrics=metrics,
                                score=objectives.scalar_score(metrics), feasible=False,
                                excluded_reason="violates constraints: " + "; ".join(cres.violations))
    return PromptEvaluation(candidate_id=cand.id, partition=partition, metrics=metrics,
                            score=objectives.scalar_score(metrics), feasible=True)


def _ranked(evals: Sequence[PromptEvaluation]) -> list[PromptEvaluation]:
    ok = [e for e in evals if e.feasible and e.score is not None]
    return sorted(ok, key=lambda e: (-(e.score or 0.0), e.candidate_id))


class VersionedPromptSelector(PromptOptimizer):
    """Evaluate every candidate on train, shortlist the ``top_n`` feasible ones, evaluate those on
    validation and select the validation winner (ties broken by candidate id)."""

    name = "versioned_selector"
    description = ("Deterministic selection among registered prompt versions: shortlist on train, "
                   "choose on validation. Never touches the holdout.")

    def __init__(self, top_n: int = 2) -> None:
        if top_n < 1:
            raise ValueError("top_n must be >= 1")
        self.top_n = top_n

    def availability(self) -> Availability:
        return Availability(available=True)

    def optimize(self, candidates: Sequence[PromptCandidate], evaluate: EvaluateFn,
                 objectives: ObjectiveSet,
                 partitions: tuple[Partition, Partition] = ("train", "validation"),
                 ) -> PromptOptimizationResult:
        _validate_candidates(candidates)
        for p in partitions:
            if p not in ALLOWED_PARTITIONS:
                raise PartitionViolation(f"partition {p!r} is not allowed: the holdout is not accessible "
                                 "to prompt optimizers")
        guarded = _guard(evaluate)
        first, second = partitions
        by_id = {c.id: c for c in candidates}
        train_evals = [_score_candidate(c, first, guarded, objectives)
                       for c in sorted(candidates, key=lambda c: c.id)]
        shortlist = _ranked(train_evals)[: self.top_n]
        val_evals = [_score_candidate(by_id[e.candidate_id], second, guarded, objectives)
                     for e in shortlist]
        winners = _ranked(val_evals)
        notes: list[str] = []
        selected = winners[0].candidate_id if winners else None
        if selected is None:
            notes.append("No viable candidate: every candidate failed, was partial or violated the "
                         "constraints.")
        else:
            notes.append(f"Shortlisted {len(shortlist)} of {len(candidates)} candidates on "
                         f"{first}; selected on {second}. Scores on {first} are optimistically "
                         "biased by the shortlisting; the holdout was not used.")
        return PromptOptimizationResult(
            optimizer=self.name, selected_candidate_id=selected,
            selected_on="validation" if selected else "none",
            evaluations=train_evals + val_evals, notes=notes)


class DSPyPromptOptimizer(PromptOptimizer):
    """Seam for DSPy-style prompt compilation. Honest about availability: reports ``available``
    only when the ``dspy`` package is importable *and* a compile bridge was supplied. The bridge
    receives the guarded evaluate callable (train/validation only) and returns the id of the
    candidate it prefers; ragoptima then re-validates that candidate on validation itself."""

    name = "dspy"
    description = ("Optional DSPy prompt compilation bridge (seam only in this milestone; not "
                   "validated against a real DSPy run).")
    requires_extra = "dspy"
    INSTALL_HINT = "pip install 'ragoptima[dspy]'"

    def __init__(self, compile_fn: CompileBridge | None = None) -> None:
        self.compile_fn = compile_fn

    def availability(self) -> Availability:
        if not _module_available("dspy"):
            return Availability(available=False, install_hint=self.INSTALL_HINT,
                                reason="optional dependency 'dspy' is not installed")
        if self.compile_fn is None:
            return Availability(
                available=False, install_hint=self.INSTALL_HINT,
                reason="dspy is installed but no compile bridge was supplied: this milestone "
                       "ships the extension seam only, not a DSPy integration")
        return Availability(available=True, install_hint=self.INSTALL_HINT)

    def optimize(self, candidates: Sequence[PromptCandidate], evaluate: EvaluateFn,
                 objectives: ObjectiveSet,
                 partitions: tuple[Partition, Partition] = ("train", "validation"),
                 ) -> PromptOptimizationResult:
        av = self.availability()
        if not av.available:
            raise PromptOptimizerUnavailable(
                f"prompt optimizer 'dspy' is unavailable: {av.reason}. Install with "
                f"{av.install_hint} and supply a compile bridge.")
        assert self.compile_fn is not None
        _validate_candidates(candidates)
        guarded = _guard(evaluate)
        chosen = self.compile_fn(candidates, guarded, objectives)
        by_id = {c.id: c for c in candidates}
        if chosen is None or chosen not in by_id:
            return PromptOptimizationResult(
                optimizer=self.name, selected_candidate_id=None, selected_on="none",
                evaluations=[], notes=[f"The DSPy bridge returned {chosen!r}, which is not a "
                                       "known candidate; nothing selected."])
        check = _score_candidate(by_id[chosen], partitions[1], guarded, objectives)
        ok = check.feasible
        return PromptOptimizationResult(
            optimizer=self.name, selected_candidate_id=chosen if ok else None,
            selected_on="validation" if ok else "none", evaluations=[check],
            notes=["Candidate proposed by the DSPy bridge and independently re-evaluated on "
                   f"{partitions[1]}." if ok else
                   f"Bridge candidate rejected on validation: {check.excluded_reason}"])


_REGISTRY: dict[str, Callable[[], PromptOptimizer]] = {
    VersionedPromptSelector.name: VersionedPromptSelector,
    DSPyPromptOptimizer.name: DSPyPromptOptimizer,
}


def get_prompt_optimizer(name: str, **kwargs: Any) -> PromptOptimizer:
    try:
        factory = _REGISTRY[name]
    except KeyError:
        raise KeyError(f"unknown prompt optimizer {name!r}; available: {sorted(_REGISTRY)}") from None
    return factory(**kwargs)  # type: ignore[call-arg]


def list_prompt_optimizers() -> list[dict[str, Any]]:
    out = []
    for name in sorted(_REGISTRY):
        opt = get_prompt_optimizer(name)
        av = opt.availability()
        out.append({"name": name, "description": opt.description, "available": av.available,
                    "reason": av.reason, "install_hint": av.install_hint,
                    "requires_extra": opt.requires_extra})
    return out


__all__ = [
    "Availability", "DSPyPromptOptimizer", "PartitionViolation", "PromptCandidate", "PromptEvaluation",
    "PromptOptimizationResult", "PromptOptimizer", "PromptOptimizerUnavailable",
    "VersionedPromptSelector", "get_prompt_optimizer", "list_prompt_optimizers",
]
