"""Configuration registry: dynamic parameter definitions, validation and cross-parameter
constraints. Nothing outside this module hard-codes the list of tunable parameters; the
optimizer, adapters and API all read it from a :class:`ConfigurationRegistry` instance."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ParamType = Literal["int", "float", "bool", "categorical"]
ParamValue = int | float | bool | str

PARAM_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ParameterDefinition(BaseModel):
    """Schema for one tunable parameter (spec section 6)."""

    model_config = ConfigDict(frozen=True)

    id: str
    display_name: str
    category: str
    type: ParamType
    default: ParamValue
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    choices: tuple[ParamValue, ...] | None = None
    tunable: bool = True
    # Parameter is only active when every listed parameter takes one of the listed values.
    depends_on: dict[str, tuple[ParamValue, ...]] = Field(default_factory=dict)
    requires_reindex: bool = False
    description: str = ""

    @model_validator(mode="after")
    def _check_definition(self) -> ParameterDefinition:
        if not PARAM_ID_PATTERN.match(self.id):
            raise ValueError(f"invalid parameter id {self.id!r}: use lowercase letters, digits "
                             "and underscores, starting with a letter (max 64 chars)")
        if self.type in ("int", "float"):
            if self.minimum is None or self.maximum is None:
                raise ValueError(f"{self.id}: numeric parameters need minimum and maximum")
            if self.minimum > self.maximum:
                raise ValueError(f"{self.id}: minimum {self.minimum} is greater than maximum "
                                 f"{self.maximum}")
            if self.step is not None and self.step <= 0:
                raise ValueError(f"{self.id}: step must be positive")
        if self.type == "categorical":
            if not self.choices:
                raise ValueError(f"{self.id}: categorical parameters need choices")
            if len(set(self.choices)) != len(self.choices):
                raise ValueError(f"{self.id}: choices must be unique")
        err = self.check_value(self.default)
        if err:
            raise ValueError(f"default is invalid: {err}")
        return self

    def check_value(self, value: Any) -> str | None:
        """Return an error message, or None when ``value`` is valid for this parameter."""
        if self.type == "bool":
            return None if isinstance(value, bool) else f"{self.id}: expected bool, got {value!r}"
        if self.type == "categorical":
            assert self.choices is not None
            return None if value in self.choices else (
                f"{self.id}: {value!r} is not one of {list(self.choices)}"
            )
        if isinstance(value, bool) or not isinstance(value, int | float):
            return f"{self.id}: expected number, got {value!r}"
        if self.type == "int" and (isinstance(value, float) and not value.is_integer()):
            return f"{self.id}: expected int, got {value!r}"
        assert self.minimum is not None and self.maximum is not None
        if not (self.minimum <= value <= self.maximum):
            return f"{self.id}: {value} outside [{self.minimum}, {self.maximum}]"
        if self.step:
            n = (value - self.minimum) / self.step
            if abs(n - round(n)) > 1e-9:
                return f"{self.id}: {value} is not on the step grid ({self.minimum} + k*{self.step})"
        return None

    def coerce(self, value: Any) -> ParamValue:
        if self.type == "float":
            return float(value)
        if self.type == "int":
            return int(value)
        return value  # type: ignore[no-any-return]


ConstraintKind = Literal["lt", "le", "gt", "ge", "eq", "ne"]


class DeclarativeConstraint(BaseModel):
    """Data-only cross-parameter constraint (no code): ``left <kind> right`` evaluated on
    normalized values, only when every ``when`` condition holds. Importable/exportable."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    message: str
    kind: ConstraintKind
    left: str
    right_param: str | None = None
    right_value: ParamValue | None = None
    when: dict[str, tuple[ParamValue, ...]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _one_rhs(self) -> DeclarativeConstraint:
        if (self.right_param is None) == (self.right_value is None):
            raise ValueError(f"{self.id}: set exactly one of right_param / right_value")
        return self

    def referenced(self) -> tuple[str, ...]:
        refs = [self.left, *([self.right_param] if self.right_param else []), *self.when]
        return tuple(dict.fromkeys(refs))

    def evaluate(self, values: Mapping[str, Any]) -> bool:
        if any(values.get(k) not in allowed for k, allowed in self.when.items()):
            return True  # not applicable
        lhs = values[self.left]
        rhs = values[self.right_param] if self.right_param else self.right_value
        try:
            if self.kind == "lt":
                return bool(lhs < rhs)
            if self.kind == "le":
                return bool(lhs <= rhs)
            if self.kind == "gt":
                return bool(lhs > rhs)
            if self.kind == "ge":
                return bool(lhs >= rhs)
            if self.kind == "eq":
                return bool(lhs == rhs)
            return bool(lhs != rhs)
        except TypeError:
            return False

    def to_constraint(self) -> Constraint:
        return Constraint(id=self.id, message=self.message, check=self.evaluate,
                          requires=self.referenced(), spec=self)


class Constraint(BaseModel):
    """Cross-parameter constraint evaluated on normalized values. ``requires`` lists the
    parameters the check reads (used to decide whether it still applies to a subset of the
    registry); ``spec`` is set when the constraint is declarative (and therefore exportable)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    id: str
    message: str
    check: Callable[[Mapping[str, Any]], bool]
    requires: tuple[str, ...] = ()
    spec: DeclarativeConstraint | None = None


class RegistryDefinition(BaseModel):
    """Pure-data (JSON/YAML-safe) description of a registry."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    parameters: list[ParameterDefinition]
    constraints: list[DeclarativeConstraint] = Field(default_factory=list)
    non_exportable_constraints: list[str] = Field(default_factory=list)


class ValidationResult(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)


class ConfigurationRegistry:
    def __init__(
        self, parameters: list[ParameterDefinition], constraints: list[Constraint] | None = None
    ) -> None:
        ids = [p.id for p in parameters]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate parameter ids")
        self._params: dict[str, ParameterDefinition] = {p.id: p for p in parameters}
        self.constraints: tuple[Constraint, ...] = tuple(constraints or [])
        for p in parameters:
            for dep, allowed in p.depends_on.items():
                if dep == p.id:
                    raise ValueError(f"{p.id} cannot depend on itself")
                if dep not in self._params:
                    raise ValueError(f"{p.id} depends on unknown parameter {dep}")
                for v in allowed:
                    err = self._params[dep].check_value(v)
                    if err:
                        raise ValueError(f"{p.id}: {v!r} is not a valid value of {dep} ({err})")
        self._check_acyclic()
        cids = [c.id for c in self.constraints]
        if len(cids) != len(set(cids)):
            raise ValueError("duplicate constraint ids")
        for c in self.constraints:
            for ref in c.requires:
                if ref not in self._params:
                    raise ValueError(f"constraint {c.id} references unknown parameter {ref}")

    def _check_acyclic(self) -> None:
        state: dict[str, int] = {}

        def visit(pid: str, path: list[str]) -> None:
            if state.get(pid) == 2:
                return
            if state.get(pid) == 1:
                raise ValueError("dependency cycle: " + " -> ".join([*path[path.index(pid):], pid]))
            state[pid] = 1
            for dep in self._params[pid].depends_on:
                visit(dep, [*path, pid])
            state[pid] = 2

        for pid in self._params:
            visit(pid, [])

    # --- dependency introspection
    def dependents(self, param_id: str) -> list[str]:
        """Parameters whose activation depends on ``param_id``."""
        return [p.id for p in self._params.values() if param_id in p.depends_on]

    def dependency_graph(self) -> dict[str, dict[str, list[Any]]]:
        return {p.id: {d: list(v) for d, v in p.depends_on.items()}
                for p in self._params.values() if p.depends_on}

    def dependency_order(self) -> list[str]:
        """Topological order: controlling parameters before the ones they activate."""
        ordered: list[str] = []
        seen: set[str] = set()

        def visit(pid: str) -> None:
            if pid in seen:
                return
            seen.add(pid)
            for dep in self._params[pid].depends_on:
                visit(dep)
            ordered.append(pid)

        for pid in self._params:
            visit(pid)
        return ordered

    # --- derivation
    def extend(
        self, parameters: Iterable[ParameterDefinition], constraints: Iterable[Constraint] = ()
    ) -> ConfigurationRegistry:
        new = list(parameters)
        for p in new:
            if p.id in self._params:
                raise ValueError(f"parameter {p.id!r} is already defined")
        return ConfigurationRegistry([*self.parameters, *new], [*self.constraints, *constraints])

    def subset(self, parameter_ids: Iterable[str]) -> ConfigurationRegistry:
        """Registry restricted to ``parameter_ids`` (e.g. what a connector can configure).

        Every kept parameter's controlling parameters must be kept too, otherwise it could never
        be activated. Constraints survive only if all parameters they read survive; Python
        constraints that do not declare ``requires`` are dropped (their inputs are unknown)."""
        wanted = list(dict.fromkeys(parameter_ids))
        for pid in wanted:
            if pid not in self._params:
                raise KeyError(pid)
        keep = set(wanted)
        for pid in wanted:
            for dep in self._params[pid].depends_on:
                if dep not in keep:
                    raise ValueError(f"{pid} depends on {dep}, which is not included "
                                     "(it could never be activated)")
        params = [p for p in self._params.values() if p.id in keep]
        cons = [c for c in self.constraints if c.requires and set(c.requires) <= keep]
        return ConfigurationRegistry(params, cons)

    # --- import / export
    def to_definition(self) -> RegistryDefinition:
        return RegistryDefinition(
            parameters=self.parameters,
            constraints=[c.spec for c in self.constraints if c.spec is not None],
            non_exportable_constraints=[c.id for c in self.constraints if c.spec is None],
        )

    @classmethod
    def from_definition(cls, definition: RegistryDefinition) -> ConfigurationRegistry:
        return cls(list(definition.parameters),
                   [c.to_constraint() for c in definition.constraints])

    @property
    def parameters(self) -> list[ParameterDefinition]:
        return list(self._params.values())

    def get(self, param_id: str) -> ParameterDefinition:
        return self._params[param_id]

    def has(self, param_id: str) -> bool:
        return param_id in self._params

    def defaults(self) -> dict[str, ParamValue]:
        return {p.id: p.default for p in self._params.values()}

    def is_active(self, param_id: str, values: Mapping[str, Any]) -> bool:
        p = self._params[param_id]
        return all(values.get(dep, self._params[dep].default) in allowed
                   for dep, allowed in p.depends_on.items())

    def normalize(self, values: Mapping[str, Any]) -> dict[str, ParamValue]:
        """Fill missing values with defaults, coerce float types, and reset parameters whose
        activating condition is not met to their default (so equivalent configurations hash
        identically)."""
        merged: dict[str, Any] = {**self.defaults(), **values}
        for pid, p in self._params.items():
            if pid in merged and p.check_value(merged[pid]) is None:
                merged[pid] = p.coerce(merged[pid])
        for pid, p in self._params.items():
            if not self.is_active(pid, merged):
                merged[pid] = p.default
        return {pid: merged[pid] for pid in self._params if pid in merged} | {
            k: v for k, v in merged.items() if k not in self._params
        }

    def validate(self, values: Mapping[str, Any]) -> ValidationResult:
        errors: list[str] = []
        for key in values:
            if key not in self._params:
                errors.append(f"unknown parameter: {key}")
        merged = {**self.defaults(), **{k: v for k, v in values.items() if k in self._params}}
        for pid, p in self._params.items():
            err = p.check_value(merged[pid])
            if err:
                errors.append(err)
        if errors:
            return ValidationResult(valid=False, errors=errors)
        norm = self.normalize(merged)
        for c in self.constraints:
            if not c.check(norm):
                errors.append(f"constraint {c.id}: {c.message}")
        return ValidationResult(valid=not errors, errors=errors)

    def requires_reindex(self, old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
        a, b = self.normalize(old), self.normalize(new)
        return any(p.requires_reindex and a[p.id] != b[p.id] for p in self._params.values())

    def grid_size_hint(self, pid: str) -> int | None:
        p = self._params[pid]
        if p.type == "categorical":
            return len(p.choices or ())
        if p.type == "bool":
            return 2
        if p.step and p.minimum is not None and p.maximum is not None:
            return int(math.floor((p.maximum - p.minimum) / p.step + 1e-9)) + 1
        return None


def _chunk_constraints() -> list[Constraint]:
    return [
        DeclarativeConstraint(
            id="overlap_lt_chunk_size",
            message="chunk_overlap must be smaller than chunk_size",
            kind="lt", left="chunk_overlap", right_param="chunk_size",
        ).to_constraint(),
        DeclarativeConstraint(
            id="top_k_le_candidate_pool",
            message="top_k must not exceed reranker_candidate_pool when reranking is enabled",
            kind="le", left="top_k", right_param="reranker_candidate_pool",
            when={"reranker_enabled": (True,)},
        ).to_constraint(),
    ]


def default_registry() -> ConfigurationRegistry:
    """Parameters supported by the reference (synthetic legal) RAG pipeline."""
    P = ParameterDefinition
    return ConfigurationRegistry(
        [
            P(id="chunk_size", display_name="Chunk size", category="document_processing",
              type="int", default=1000, minimum=200, maximum=2000, step=100, requires_reindex=True,
              description="Target chunk length in tokens."),
            P(id="chunk_overlap", display_name="Chunk overlap", category="document_processing",
              type="int", default=100, minimum=0, maximum=300, step=25, requires_reindex=True,
              description="Tokens shared between adjacent chunks; must be < chunk_size."),
            P(id="chunking_strategy", display_name="Chunking strategy",
              category="document_processing", type="categorical", default="fixed",
              choices=("fixed", "recursive", "semantic"), requires_reindex=True,
              description="How documents are split into chunks."),
            P(id="embedding_model", display_name="Embedding model", category="embeddings",
              type="categorical", default="sim-embed-small",
              choices=("sim-embed-small", "sim-embed-large"), requires_reindex=True,
              description="Simulated embedding model (deterministic; no external API)."),
            P(id="retrieval_strategy", display_name="Retrieval strategy", category="retrieval",
              type="categorical", default="dense",
              choices=("dense", "sparse", "hybrid", "multi_query"),
              description="Retrieval algorithm."),
            P(id="top_k", display_name="Top K", category="retrieval", type="int", default=5,
              minimum=1, maximum=20, step=1, description="Documents passed to generation."),
            P(id="bm25_weight", display_name="BM25 weight", category="retrieval", type="float",
              default=0.5, minimum=0.0, maximum=1.0, step=0.05,
              depends_on={"retrieval_strategy": ("hybrid",)},
              description="Weight of sparse scores in hybrid fusion; dense weight = 1 - bm25_weight "
                          "so weights are normalized by construction."),
            P(id="reranker_enabled", display_name="Reranker enabled", category="reranking",
              type="bool", default=False, description="Rerank a candidate pool before top_k."),
            P(id="reranker_candidate_pool", display_name="Reranker candidate pool",
              category="reranking", type="int", default=20, minimum=5, maximum=50, step=5,
              depends_on={"reranker_enabled": (True,)},
              description="Candidates retrieved before reranking."),
            P(id="temperature", display_name="Temperature", category="generation", type="float",
              default=0.2, minimum=0.0, maximum=1.0, step=0.1,
              description="Sampling temperature."),
            P(id="max_output_tokens", display_name="Max output tokens", category="generation",
              type="int", default=256, minimum=64, maximum=1024, step=64,
              description="Generation length cap; drives output-token cost."),
            P(id="system_prompt_version", display_name="System prompt version",
              category="generation", type="categorical", default="v1",
              choices=("v1", "v2", "v3"), description="Versioned system prompt template."),
            P(id="abstention_threshold", display_name="Abstention threshold",
              category="generation", type="float", default=0.0, minimum=0.0, maximum=1.0,
              step=0.05,
              description="Abstain when retrieval confidence falls below this value."),
        ],
        _chunk_constraints(),
    )
