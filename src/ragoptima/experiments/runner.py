"""Experiment runner: executes one configuration over a list of cases and evaluates it.

The runner only sees a ``Sequence[TestCase]`` - callers pass train/validation cases from
:class:`~ragoptima.datasets.model.OptimizationView`. It never has access to the holdout partition.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from ragoptima.adapters.base import AdapterError, RAGAdapter, RAGResponse
from ragoptima.config.snapshot import hash_values
from ragoptima.datasets.model import TestCase
from ragoptima.evaluation.aggregate import AggregateResult, aggregate
from ragoptima.evaluation.evaluators import (
    CaseEvaluation,
    EvaluatorRegistry,
    PricingTable,
    evaluate_case,
)


class ExperimentResult(BaseModel):
    config: dict[str, Any]
    config_hash: str
    aggregate: AggregateResult
    case_evaluations: list[CaseEvaluation]
    cost: float
    requires_reindex: bool = False
    simulated: bool = False
    failed: bool = False
    failure_reason: str | None = None
    budget_aborted: bool = False
    wall_seconds: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExperimentRunner:
    def __init__(
        self,
        adapter: RAGAdapter,
        evaluators: EvaluatorRegistry,
        pricing: PricingTable,
        k: int = 5,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.0,
        fail_threshold: float = 0.5,
    ) -> None:
        self.adapter = adapter
        self.evaluators = evaluators
        self.pricing = pricing
        self.k = k
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self.fail_threshold = fail_threshold

    def _query(self, question: str) -> RAGResponse:
        attempt = 0
        while True:
            try:
                return self.adapter.execute_query(question)
            except AdapterError as e:
                if not e.retryable or attempt >= self.max_retries:
                    raise
                attempt += 1
                if self.retry_backoff_seconds:
                    time.sleep(self.retry_backoff_seconds * 2 ** (attempt - 1))

    def run(self, config: Mapping[str, Any], cases: Sequence[TestCase],
            cost_limit: float | None = None) -> ExperimentResult:
        """Execute ``config`` over ``cases``.

        ``cost_limit`` is a hard cap for this run: before each case the runner projects the
        spend with the most expensive case seen so far and aborts instead of exceeding the cap
        (the very first case cannot be projected, so a limit below one case's cost can be
        exceeded by at most that one case).
        """
        started = time.monotonic()
        # Fresh state every run so one experiment can never leak into the next.
        self.adapter.reset_configuration()
        outcome = self.adapter.validate_configuration(config)
        if not outcome.valid:
            raise AdapterError("invalid configuration: " + "; ".join(outcome.errors))
        applied = self.adapter.apply_configuration(config)
        full_config = self.adapter.get_configuration()

        evals: list[CaseEvaluation] = []
        spent = 0.0
        max_case_cost = 0.0
        first_error: str | None = None
        budget_aborted = False
        for case in cases:
            if cost_limit is not None and spent + max_case_cost > cost_limit:
                budget_aborted = True
                break
            try:
                resp = self._query(case.question)
                ev = evaluate_case(case, resp, self.evaluators, self.k, self.pricing)
                c = float(ev.metrics.get("cost") or 0.0)
                spent += c
                max_case_cost = max(max_case_cost, c)
                evals.append(ev)
            except AdapterError as e:
                first_error = first_error or str(e)
                evals.append(evaluate_case(case, None, self.evaluators, self.k, self.pricing,
                                           error=str(e)))
        agg = aggregate(evals)
        err_rate = agg.n_errors / agg.n_cases if agg.n_cases else 1.0
        failed = budget_aborted or agg.n_cases == 0 or err_rate >= self.fail_threshold
        reason: str | None = None
        if budget_aborted:
            reason = (f"cost limit {cost_limit:.6g} would be exceeded after {len(evals)} of "
                      f"{len(cases)} cases")
        elif failed:
            reason = f"error rate {err_rate:.0%} >= {self.fail_threshold:.0%}: {first_error}"
        return ExperimentResult(
            config=full_config, config_hash=hash_values(full_config), aggregate=agg,
            case_evaluations=evals, cost=float(agg.metrics.get("total_cost") or 0.0),
            requires_reindex=applied.requires_reindex,
            simulated=bool(self.adapter.get_capabilities().simulated),
            failed=failed, failure_reason=reason, budget_aborted=budget_aborted,
            wall_seconds=time.monotonic() - started,
            metadata=self.adapter.get_execution_metadata(),
        )
