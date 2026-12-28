"""Test doubles for the orchestration layer: a scriptable service that checkpoints into a shared
in-memory "world" (standing in for the application DB + Optuna storage), and a fake clock."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from ragoptima.demo import build_spec
from ragoptima.optimization.engine import Algorithm
from ragoptima.service import OptimizationResult


class ProcessKilled(BaseException):
    """Simulates SIGKILL: not an Exception, so no handler in the executor can run."""


class FakeClock:
    def __init__(self) -> None:
        self.t = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += timedelta(seconds=seconds)


class FakeWorld:
    """Durable state that survives 'worker restarts' (new FakeService instances)."""

    def __init__(self, total_trials: int = 5) -> None:
        self.total_trials = total_trials
        self.studies: dict[str, dict[str, Any]] = {}
        self.trial_log: list[tuple[str, int]] = []   # every executed trial, in order
        self.crash_queue: list[int] = []             # raise RuntimeError once at these trial numbers
        self.kill_at: int | None = None              # raise ProcessKilled at this trial number
        self.permanent_error: Exception | None = None
        self.after_trial: dict[int, Callable[[], None]] = {}
        self.trial_delay = 0.0                       # seconds of simulated work per trial
        self.services_created = 0
        self._n = 0


class FakeRepo:
    def __init__(self, world: FakeWorld) -> None:
        self.w = world

    def get_study(self, study_id: str) -> dict[str, Any]:
        if study_id not in self.w.studies:
            raise KeyError(study_id)
        return {"id": study_id, **self.w.studies[study_id]}

    def set_study_status(self, study_id: str, status: str, stop_reason: str | None = None,
                         summary: dict[str, Any] | None = None) -> None:
        st = self.w.studies[study_id]
        st["status"] = status
        if stop_reason is not None:
            st["stop_reason"] = stop_reason

    def list_evaluations(self, study_id: str | None = None, kind: str | None = None
                         ) -> list[dict[str, Any]]:
        st = self.w.studies.get(study_id or "", {})
        out = []
        if kind == "baseline" and st.get("baseline"):
            out.append({"id": "b"})
        if kind == "holdout" and st.get("holdout"):
            out.append({"id": "h"})
        return out


class FakeService:
    def __init__(self, world: FakeWorld) -> None:
        self.w = world
        self.repo = FakeRepo(world)
        self._cancel = False
        world.services_created += 1

    def cancel(self) -> None:
        self._cancel = True

    def run_optimization(self, spec: Any, on_trial: Callable[[dict[str, Any]], None] | None = None,
                         on_study_created: Callable[[str], None] | None = None) -> OptimizationResult:
        if self.w.permanent_error is not None:
            raise self.w.permanent_error
        self.w._n += 1
        sid = f"study-{self.w._n}"
        self.w.studies[sid] = {"status": "created", "algorithm": spec.algorithm.value,
                               "done": 0, "baseline": False, "holdout": False,
                               "stop_reason": None, "summary": None}
        if on_study_created:
            on_study_created(sid)
        self.w.studies[sid]["baseline"] = True
        return self._loop(sid, on_trial)

    def resume_study(self, study_id: str, budget: Any = None,
                     on_trial: Callable[[dict[str, Any]], None] | None = None) -> OptimizationResult:
        return self._loop(study_id, on_trial)

    def _loop(self, sid: str, on_trial: Callable[[dict[str, Any]], None] | None
              ) -> OptimizationResult:
        st = self.w.studies[sid]
        st["status"] = "running"
        self._cancel = False
        while st["done"] < self.w.total_trials and not self._cancel:
            n = st["done"]
            if self.w.crash_queue and self.w.crash_queue[0] == n:
                self.w.crash_queue.pop(0)
                raise RuntimeError("worker exploded")
            if self.w.kill_at == n:
                self.w.kill_at = None
                raise ProcessKilled()
            st["done"] += 1
            self.w.trial_log.append((sid, n))
            if self.w.trial_delay:
                time.sleep(self.w.trial_delay)
            hook = self.w.after_trial.get(n)
            if hook:
                hook()
            if on_trial:
                on_trial({"number": n, "state": "complete", "score": 0.1 * n})
        status = "cancelled" if self._cancel and st["done"] < self.w.total_trials else "completed"
        if status == "completed":
            st["holdout"] = True
        st["status"] = status
        return OptimizationResult(
            study_id=sid, status=status,
            stop_reason="cancelled" if status == "cancelled" else "max_trials",
            n_trials=st["done"], baseline_score=0.1, best_score=0.5, improvement=0.4,
            baseline_config={}, winner_config=None, selected_on="validation",
            total_search_cost=0.0, simulated=True)


def job_spec(algorithm: Algorithm = Algorithm.RANDOM, trials: int = 5, seed: int = 0
             ) -> dict[str, Any]:
    return build_spec(algorithm=algorithm, max_trials=trials, seed=seed,
                      name="t").model_dump(mode="json")
