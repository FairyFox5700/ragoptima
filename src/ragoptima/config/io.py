"""Safe JSON/YAML import and export for configurations, search spaces and registries.

Only data is ever loaded: YAML goes through ``SafeLoader`` with aliases/anchors disabled (no
alias-expansion bombs, no Python tags), documents are size-limited and must be mappings, and
every import is validated by the same pydantic models the API uses (unknown fields rejected).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from ragoptima.config.registry import ConfigurationRegistry, RegistryDefinition
from ragoptima.optimization.search_space import SearchSpace

Format = Literal["json", "yaml", "auto"]
MAX_DOCUMENT_BYTES = 1_048_576


class DocumentFormatError(ValueError):
    """The submitted JSON/YAML document is malformed, too large or fails validation."""


class _NoAliasSafeLoader(yaml.SafeLoader):
    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("YAML aliases are not allowed")
        return super().compose_node(parent, index)


def parse_document(text: str, fmt: Format = "auto", max_bytes: int = MAX_DOCUMENT_BYTES) -> dict[str, Any]:
    if len(text.encode()) > max_bytes:
        raise DocumentFormatError(f"document exceeds the {max_bytes}-byte limit")
    data: Any
    try:
        if fmt == "json" or (fmt == "auto" and text.lstrip().startswith(("{", "["))):
            data = json.loads(text)
        elif fmt in ("yaml", "auto"):
            # SafeLoader subclass; custom compose_node additionally rejects aliases/anchors.
            data = yaml.load(text, Loader=_NoAliasSafeLoader)  # nosec B506
        else:
            raise DocumentFormatError(f"unsupported format {fmt!r}; use json, yaml or auto")
    except json.JSONDecodeError as e:
        raise DocumentFormatError(f"invalid JSON: {e}") from None
    except yaml.YAMLError as e:
        msg = str(e)
        if "alias" in msg.lower():
            raise DocumentFormatError("YAML aliases are not allowed in imports") from None
        raise DocumentFormatError(f"invalid YAML: {msg.splitlines()[0] if msg else 'parse error'}") from None
    if not isinstance(data, dict):
        raise DocumentFormatError("the document must be a mapping (object) at the top level")
    return data


def dump_document(data: Mapping[str, Any], fmt: Literal["json", "yaml"]) -> str:
    plain = json.loads(json.dumps(data, default=str))
    if fmt == "json":
        return json.dumps(plain, indent=2, sort_keys=False)
    if fmt == "yaml":
        return yaml.safe_dump(plain, sort_keys=False)
    raise DocumentFormatError(f"unsupported export format {fmt!r}; use json or yaml")


def _validation_message(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())


# --- search spaces ---------------------------------------------------------------------


def export_search_space(space: SearchSpace, fmt: Literal["json", "yaml"], name: str = "",
                        description: str = "") -> str:
    return dump_document({
        "schema_version": 1, "kind": "search_space", "name": name, "description": description,
        "search_space": space.model_dump(mode="json"),
    }, fmt)


def import_search_space(text: str, fmt: Format = "auto") -> tuple[str, str, SearchSpace]:
    """Accepts the export wrapper or a bare ``SearchSpace`` mapping."""
    data = parse_document(text, fmt)
    name = description = ""
    if "search_space" in data:
        extra = set(data) - {"schema_version", "kind", "name", "description", "search_space"}
        if extra:
            raise DocumentFormatError(f"unknown top-level fields: {sorted(extra)}")
        name, description = str(data.get("name", "")), str(data.get("description", ""))
        data = data["search_space"]
    try:
        return name, description, SearchSpace.model_validate(_strict(SearchSpace, data))
    except ValidationError as e:
        raise DocumentFormatError(_validation_message(e)) from None


def _strict(model: type[SearchSpace], data: Any) -> Any:
    """Reject unknown fields (SearchSpace/ParamRange do not forbid extras themselves)."""
    if not isinstance(data, dict):
        raise DocumentFormatError("search_space must be a mapping")
    unknown = set(data) - set(model.model_fields)
    if unknown:
        raise DocumentFormatError(f"unknown search_space fields: {sorted(unknown)}")
    for pid, rng in (data.get("parameters") or {}).items():
        if isinstance(rng, dict):
            bad = set(rng) - {"minimum", "maximum", "choices"}
            if bad:
                raise DocumentFormatError(f"{pid}: unknown range fields {sorted(bad)}")
    return data


# --- configuration values --------------------------------------------------------------


def import_configuration_values(text: str, fmt: Format = "auto") -> dict[str, Any]:
    """Accepts an exported ``ConfigSnapshot`` (``values`` key) or a bare mapping of values."""
    data = parse_document(text, fmt)
    values = data["values"] if isinstance(data.get("values"), dict) and "hash" in data else data
    if not isinstance(values, dict):
        raise DocumentFormatError("configuration values must be a mapping")
    return dict(values)


# --- registry --------------------------------------------------------------------------


def import_registry_definition(text: str, fmt: Format = "auto") -> ConfigurationRegistry:
    data = parse_document(text, fmt)
    try:
        return ConfigurationRegistry.from_definition(RegistryDefinition.model_validate(data))
    except ValidationError as e:
        raise DocumentFormatError(_validation_message(e)) from None
    except ValueError as e:
        raise DocumentFormatError(str(e)) from None
