"""Immutable, hashed configuration snapshots with JSON/YAML round-tripping."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from ragoptima.config.registry import ConfigurationRegistry


def hash_values(values: Mapping[str, Any]) -> str:
    canonical = json.dumps(dict(values), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class ConfigSnapshot(BaseModel):
    """A frozen configuration. Values are exposed as a read-only mapping; changes go through
    :meth:`derive`, which creates a new version that points at its parent."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    config_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    version: int = 1
    values: Any  # always a read-only MappingProxyType (see _freeze)
    hash: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    parent_id: str | None = None
    description: str = ""

    @field_validator("values", mode="before")
    @classmethod
    def _freeze(cls, v: Mapping[str, Any]) -> Mapping[str, Any]:
        return MappingProxyType(dict(v))

    @field_serializer("values")
    def _ser_values(self, v: Mapping[str, Any]) -> dict[str, Any]:
        return dict(v)

    @classmethod
    def create(
        cls,
        registry: ConfigurationRegistry,
        values: Mapping[str, Any],
        description: str = "",
        parent: ConfigSnapshot | None = None,
    ) -> ConfigSnapshot:
        result = registry.validate(values)
        if not result.valid:
            raise ValueError("invalid configuration: " + "; ".join(result.errors))
        norm = registry.normalize(values)
        return cls(
            values=norm,
            hash=hash_values(norm),
            description=description,
            parent_id=parent.config_id if parent else None,
            version=parent.version + 1 if parent else 1,
        )

    def derive(
        self, registry: ConfigurationRegistry, overrides: Mapping[str, Any], description: str = ""
    ) -> ConfigSnapshot:
        return ConfigSnapshot.create(
            registry, {**self.values, **overrides}, description=description, parent=self
        )

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    @classmethod
    def from_json(cls, text: str) -> ConfigSnapshot:
        return cls.model_validate_json(text)

    def to_yaml(self) -> str:
        return yaml.safe_dump(json.loads(self.model_dump_json()), sort_keys=True)

    @classmethod
    def from_yaml(cls, text: str) -> ConfigSnapshot:
        return cls.model_validate(yaml.safe_load(text))
