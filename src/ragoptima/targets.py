"""What an optimization study runs against.

By default a study targets the built-in simulated legal-RAG application, its demo dataset and a
search space given inline. A request can instead name - by explicit, optional ids - a registered
application, an imported dataset (version) and a saved search space (version) of the caller's own
tenant. :class:`TargetSelection` is that request-side part (ids only, stored in the study spec);
:class:`StudyTarget` is the server-side result of resolving and validating it (an adapter that is
already connected, the registry the application really owns, the immutable dataset version and
search-space version actually used), and :meth:`StudyTarget.describe` is the reproducible record
written into the study.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ragoptima.adapters.base import RAGAdapter
from ragoptima.config.registry import ConfigurationRegistry
from ragoptima.datasets.model import DatasetVersion
from ragoptima.optimization.search_space import SearchSpace


class TargetSelection(BaseModel):
    """Ids that redirect a study to registered catalog records. All optional; empty = the
    built-in simulated demo (unchanged behaviour)."""

    model_config = ConfigDict(extra="forbid")

    application_id: str | None = Field(default=None, max_length=64)
    dataset_id: str | None = Field(default=None, max_length=64)
    dataset_version: int | None = Field(default=None, ge=1)
    search_space_id: str | None = Field(default=None, max_length=64)
    search_space_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _versions_need_ids(self) -> TargetSelection:
        if self.dataset_version is not None and self.dataset_id is None:
            raise ValueError("dataset_version needs dataset_id")
        if self.search_space_version is not None and self.search_space_id is None:
            raise ValueError("search_space_version needs search_space_id")
        return self

    def is_empty(self) -> bool:
        return not any(v is not None for v in self.model_dump().values())

    @classmethod
    def from_fields(cls, **kw: Any) -> TargetSelection | None:
        """``None`` when no id was given (so the spec stays identical to a demo spec)."""
        sel = cls(**{k: v for k, v in kw.items() if v is not None})
        return None if sel.is_empty() else sel


@dataclass
class StudyTarget:
    application_id: str
    application_type: str
    application_hash: str
    adapter: RAGAdapter
    registry: ConfigurationRegistry
    dataset: DatasetVersion
    dataset_id: str
    dataset_version: int
    base_config: dict[str, Any]
    search_space: SearchSpace | None = None
    search_space_id: str | None = None
    search_space_version: int | None = None
    search_space_hash: str | None = None
    warnings: list[str] = field(default_factory=list)

    def describe(self) -> dict[str, Any]:
        """JSON record stored with the study: enough to reproduce and to analyse it later."""
        caps = self.adapter.get_capabilities()
        return {
            "application_id": self.application_id, "application_type": self.application_type,
            "application_hash": self.application_hash,
            "dataset_id": self.dataset_id, "dataset_version": self.dataset_version,
            "dataset_hash": self.dataset.content_hash,
            "search_space_id": self.search_space_id,
            "search_space_version": self.search_space_version,
            "search_space_hash": self.search_space_hash,
            "base_config": dict(self.base_config),
            "registry": self.registry.to_definition().model_dump(mode="json"),
            "capabilities": {
                "simulated": caps.simulated, "supported_parameters": caps.supported_parameters,
                "unsupported_parameters": caps.unsupported_parameters,
                "requires_reindex": caps.requires_reindex, "notes": caps.notes},
            "warnings": list(self.warnings),
        }
