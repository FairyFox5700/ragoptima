"""Framework-independent RAG adapter contract.

Nothing here imports LangChain, LlamaIndex or any vendor SDK. Adapters for those frameworks (or
for black-box HTTP APIs) implement :class:`RAGAdapter` and declare honestly, via
:class:`Capabilities`, which parameters they can and cannot change. The optimizer never tests a
parameter an adapter did not declare as supported.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field


class AdapterError(RuntimeError):
    """Raised by adapters. ``retryable`` marks transient failures (timeouts, rate limits)."""

    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class UnsupportedParameterError(AdapterError):
    """A parameter was requested that this adapter cannot configure."""


class HealthStatus(BaseModel):
    healthy: bool
    simulated: bool = False
    detail: str = ""
    # False when no real reachability check was possible (e.g. no health endpoint declared).
    verified: bool = True


class Capabilities(BaseModel):
    simulated: bool = False
    supported_parameters: list[str]
    unsupported_parameters: list[str] = Field(default_factory=list)
    requires_reindex: list[str] = Field(default_factory=list)
    per_request: list[str] = Field(default_factory=list)
    requires_infrastructure_change: list[str] = Field(default_factory=list)
    retrieval_methods: list[str] = Field(default_factory=list)
    embedding_providers: list[str] = Field(default_factory=list)
    generation_providers: list[str] = Field(default_factory=list)
    # Honesty fields: why a parameter is not configurable, and free-form caveats.
    unsupported_reasons: dict[str, str] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class ValidationOutcome(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list)


class ApplyResult(BaseModel):
    applied: dict[str, Any]
    requires_reindex: bool


class TokenUsage(BaseModel):
    input: int = 0
    output: int = 0

    @property
    def total(self) -> int:
        return self.input + self.output


class RetrievedDocument(BaseModel):
    doc_id: str
    chunk_id: str
    text: str
    score: float = 0.0


class RAGResponse(BaseModel):
    answer: str
    retrieved_documents: list[RetrievedDocument] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    abstained: bool = False
    latency_ms: float
    latency_breakdown: dict[str, float] = Field(default_factory=dict)
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    metadata: dict[str, Any] = Field(default_factory=dict)
    simulated: bool = False


class RAGAdapter(ABC):
    """Uniform control surface over any RAG application."""

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def health_check(self) -> HealthStatus: ...

    @abstractmethod
    def get_capabilities(self) -> Capabilities: ...

    @abstractmethod
    def get_configuration(self) -> dict[str, Any]: ...

    @abstractmethod
    def validate_configuration(self, values: Mapping[str, Any]) -> ValidationOutcome: ...

    @abstractmethod
    def apply_configuration(self, values: Mapping[str, Any]) -> ApplyResult:
        """Apply (a subset of) parameters. Must raise instead of silently ignoring a parameter
        the adapter cannot honour."""

    @abstractmethod
    def execute_query(self, query: str) -> RAGResponse: ...

    @abstractmethod
    def get_execution_metadata(self) -> dict[str, Any]: ...

    @abstractmethod
    def reset_configuration(self) -> None: ...
