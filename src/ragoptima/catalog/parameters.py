"""Parameter registry service: built-in + operator-defined (custom) parameters and constraints.

Built-in definitions are read-only. Custom definitions are persisted, validated for dependency
integrity (known controlling parameters, valid dependency values, no cycles) and cannot be
changed incompatibly or deleted while a stored configuration, search space or connector uses
them. The *effective* registry (built-in + custom) feeds every validation in the API.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Literal

from pydantic import ValidationError

from ragoptima.catalog.errors import (
    ConflictError,
    InUseError,
    NotFoundError,
    ReadOnlyError,
    ValidationFailedError,
)
from ragoptima.catalog.pagination import PageParams, paginate_list
from ragoptima.config.io import (
    DocumentFormatError,
    dump_document,
    parse_document,
)
from ragoptima.config.registry import (
    ConfigurationRegistry,
    DeclarativeConstraint,
    ParameterDefinition,
    RegistryDefinition,
    default_registry,
)
from ragoptima.persistence.catalog_repo import CatalogRepository, DuplicateNameError

COSMETIC_FIELDS = {"display_name", "description", "category"}
REGISTRY_CACHE_SECONDS = 5.0  # other processes may change the tenant's parameters

class ParameterService:
    def __init__(self, repo: CatalogRepository, base: ConfigurationRegistry | None = None) -> None:
        self.repo = repo
        self.base = base or default_registry()
        self._builtin_ids = {p.id for p in self.base.parameters}
        self._builtin_constraints = {c.id for c in self.base.constraints}
        self._cached: ConfigurationRegistry | None = None
        self._cached_at = 0.0
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ effective registry
    def _build(self) -> ConfigurationRegistry:
        params = [ParameterDefinition.model_validate(d)
                  for d in self.repo.list_custom_parameter_definitions()]
        cons = [DeclarativeConstraint.model_validate(s).to_constraint()
                for s in self.repo.list_custom_constraint_specs()]
        return self.base.extend(params, cons)

    def registry(self) -> ConfigurationRegistry:
        with self._lock:
            if self._cached is None or time.monotonic() - self._cached_at > REGISTRY_CACHE_SECONDS:
                self._cached = self._build()
                self._cached_at = time.monotonic()
            return self._cached

    def _invalidate(self) -> None:
        with self._lock:
            self._cached = None

    def source_of(self, param_id: str) -> Literal["builtin", "custom"]:
        return "builtin" if param_id in self._builtin_ids else "custom"

    # ------------------------------------------------------------------ read
    def _describe(self, reg: ConfigurationRegistry, p: ParameterDefinition) -> dict[str, Any]:
        d = p.model_dump(mode="json")
        d["source"] = self.source_of(p.id)
        d["dependents"] = reg.dependents(p.id)
        d["constraints"] = [c.id for c in reg.constraints if p.id in c.requires]
        d["grid_size_hint"] = reg.grid_size_hint(p.id)
        return d

    def list_parameters(self, params: PageParams, *, category: str | None = None,
                        type: str | None = None, source: str | None = None,
                        tunable: bool | None = None, requires_reindex: bool | None = None,
                        q: str | None = None, supported: set[str] | None = None) -> dict[str, Any]:
        reg = self.registry()
        items = reg.parameters
        if category:
            items = [p for p in items if p.category == category]
        if type:
            items = [p for p in items if p.type == type]
        if source:
            items = [p for p in items if self.source_of(p.id) == source]
        if tunable is not None:
            items = [p for p in items if p.tunable == tunable]
        if requires_reindex is not None:
            items = [p for p in items if p.requires_reindex == requires_reindex]
        if supported is not None:
            items = [p for p in items if p.id in supported]
        if q:
            ql = q.lower()
            items = [p for p in items if ql in p.id.lower() or ql in p.display_name.lower()
                     or ql in p.description.lower()]
        order = {pid: i for i, pid in enumerate(reg.dependency_order())}
        try:
            page = paginate_list(items, params, sort_keys={
                "id": lambda p: p.id, "category": lambda p: (p.category, p.id),
                "type": lambda p: (p.type, p.id), "display_name": lambda p: p.display_name.lower(),
                "dependency_order": lambda p: order[p.id]}, default_sort="dependency_order")
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_sort") from None
        page["items"] = [self._describe(reg, p) for p in page["items"]]
        page["categories"] = sorted({p.category for p in reg.parameters})
        return page

    def get(self, param_id: str) -> dict[str, Any]:
        reg = self.registry()
        try:
            p = reg.get(param_id)
        except KeyError:
            raise NotFoundError(f"parameter {param_id!r} not found") from None
        d = self._describe(reg, p)
        d["depends_on_graph"] = reg.dependency_graph().get(param_id, {})
        if d["source"] == "custom":
            d["usage"] = self.repo.parameter_usage(param_id, p.default)
        return d

    # ------------------------------------------------------------------ write (custom only)
    def _extend_or_fail(self, new: list[ParameterDefinition]) -> ConfigurationRegistry:
        try:
            return self.registry().extend(new)
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_parameter") from None

    def create(self, definition: dict[str, Any]) -> dict[str, Any]:
        try:
            p = ParameterDefinition.model_validate(definition)
        except ValidationError as e:
            raise ValidationFailedError(_msg(e), code="invalid_parameter") from None
        if p.id in self._builtin_ids:
            raise ReadOnlyError(f"{p.id!r} is a built-in parameter and cannot be redefined")
        if p.id in {q.id for q in self.registry().parameters}:
            raise ConflictError(f"parameter {p.id!r} already exists", code="duplicate_id")
        self._extend_or_fail([p])
        try:
            self.repo.create_custom_parameter(p.id, p.model_dump(mode="json"))
        except DuplicateNameError:
            raise ConflictError(f"parameter {p.id!r} already exists") from None
        self._invalidate()
        return self.get(p.id)

    def update(self, param_id: str, definition: dict[str, Any]) -> dict[str, Any]:
        if param_id in self._builtin_ids:
            raise ReadOnlyError(f"{param_id!r} is a built-in parameter and cannot be modified")
        try:
            old = self.repo.get_custom_parameter(param_id)
        except KeyError:
            raise NotFoundError(f"parameter {param_id!r} not found") from None
        try:
            new = ParameterDefinition.model_validate({**definition, "id": param_id})
        except ValidationError as e:
            raise ValidationFailedError(_msg(e), code="invalid_parameter") from None
        old_def = ParameterDefinition.model_validate(
            {k: v for k, v in old.items() if k not in ("created_at", "updated_at")})
        changed = {k for k in ParameterDefinition.model_fields
                   if getattr(old_def, k) != getattr(new, k)}
        usage = self.repo.parameter_usage(param_id, old_def.default)
        if changed - COSMETIC_FIELDS and usage:
            raise InUseError(
                f"{param_id!r} is used and only display_name/description/category can change; "
                "create a new parameter instead", details={"usage": usage, "changed": sorted(changed)})
        others = [p for p in self.registry().parameters if p.id != param_id]
        try:
            ConfigurationRegistry([*others, new], list(self.registry().constraints))
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_parameter") from None
        self.repo.update_custom_parameter(param_id, new.model_dump(mode="json"))
        self._invalidate()
        return self.get(param_id)

    def delete(self, param_id: str) -> None:
        if param_id in self._builtin_ids:
            raise ReadOnlyError(f"{param_id!r} is a built-in parameter and cannot be deleted")
        reg = self.registry()
        if param_id not in {p.id for p in reg.parameters}:
            raise NotFoundError(f"parameter {param_id!r} not found")
        deps = reg.dependents(param_id)
        usage = self.repo.parameter_usage(param_id, reg.get(param_id).default)
        cons = [c.id for c in reg.constraints if param_id in c.requires]
        if deps or usage or cons:
            raise InUseError(f"{param_id!r} is still referenced and cannot be deleted",
                             details={"dependents": deps, "usage": usage, "constraints": cons})
        self.repo.delete_custom_parameter(param_id)
        self._invalidate()

    # ------------------------------------------------------------------ constraints
    def list_constraints(self) -> list[dict[str, Any]]:
        out = []
        for c in self.registry().constraints:
            out.append({"id": c.id, "message": c.message, "requires": list(c.requires),
                        "source": "builtin" if c.id in self._builtin_constraints else "custom",
                        "spec": c.spec.model_dump(mode="json") if c.spec else None,
                        "exportable": c.spec is not None})
        return out

    def create_constraint(self, spec: dict[str, Any]) -> dict[str, Any]:
        try:
            c = DeclarativeConstraint.model_validate(spec)
            if c.id not in {x.id for x in self.registry().constraints}:
                self.registry().extend([], [c.to_constraint()])
        except ValidationError as e:
            raise ValidationFailedError(_msg(e), code="invalid_constraint") from None
        except ValueError as e:
            raise ValidationFailedError(str(e), code="invalid_constraint") from None
        if c.id in self._builtin_constraints:
            raise ReadOnlyError(f"{c.id!r} is a built-in constraint")
        if c.id in {x.id for x in self.registry().constraints}:
            raise ConflictError(f"constraint {c.id!r} already exists", code="duplicate_id")
        # a new constraint must not make the all-defaults configuration invalid
        reg = self.registry().extend([], [c.to_constraint()])
        res = reg.validate(reg.defaults())
        if not res.valid:
            raise ValidationFailedError("the constraint rejects the default configuration: "
                                        + "; ".join(res.errors), code="invalid_constraint")
        try:
            self.repo.create_custom_constraint(c.id, c.model_dump(mode="json"))
        except DuplicateNameError:
            raise ConflictError(f"constraint {c.id!r} already exists") from None
        self._invalidate()
        return next(x for x in self.list_constraints() if x["id"] == c.id)

    def delete_constraint(self, cid: str) -> None:
        if cid in self._builtin_constraints:
            raise ReadOnlyError(f"{cid!r} is a built-in constraint")
        try:
            self.repo.delete_custom_constraint(cid)
        except KeyError:
            raise NotFoundError(f"constraint {cid!r} not found") from None
        self._invalidate()

    # ------------------------------------------------------------------ import / export
    def export(self, fmt: Literal["json", "yaml"], source: Literal["all", "custom"] = "all") -> str:
        defn = self.registry().to_definition()
        if source == "custom":
            defn = defn.model_copy(update={
                "parameters": [p for p in defn.parameters if p.id not in self._builtin_ids],
                "constraints": [c for c in defn.constraints if c.id not in self._builtin_constraints],
                "non_exportable_constraints": []})
        return dump_document(defn.model_dump(mode="json"), fmt)

    def import_definition(self, text: str, fmt: Literal["json", "yaml", "auto"] = "auto",
                          dry_run: bool = False) -> dict[str, Any]:
        """Import custom parameters/constraints. Built-ins that appear unchanged are skipped; a
        changed built-in is an error. Atomic: any problem rejects the whole import."""
        try:
            data = parse_document(text, fmt)
            defn = RegistryDefinition.model_validate(data)
        except DocumentFormatError as e:
            raise ValidationFailedError(str(e), code="invalid_document") from None
        except ValidationError as e:
            raise ValidationFailedError(_msg(e), code="invalid_document") from None
        builtin = {p.id: p for p in self.base.parameters}
        existing = {p.id: p for p in self.registry().parameters}
        errors: list[str] = []
        to_create: list[ParameterDefinition] = []
        skipped: list[str] = []
        for p in defn.parameters:
            if p.id in builtin:
                if p != builtin[p.id]:
                    errors.append(f"{p.id}: differs from the built-in definition (read-only)")
                else:
                    skipped.append(p.id)
            elif p.id in existing:
                if p != existing[p.id]:
                    errors.append(f"{p.id}: already exists with a different definition; use update")
                else:
                    skipped.append(p.id)
            else:
                to_create.append(p)
        cons_new = [c for c in defn.constraints if c.id not in self._builtin_constraints
                    and c.id not in {x.id for x in self.registry().constraints}]
        if not errors:
            try:
                reg = self.registry().extend(to_create, [c.to_constraint() for c in cons_new])
                res = reg.validate(reg.defaults())
                if not res.valid:
                    errors.extend(res.errors)
            except ValueError as e:
                errors.append(str(e))
        if errors:
            raise ValidationFailedError("; ".join(errors), code="invalid_import",
                                        details={"errors": errors})
        if not dry_run:
            for p in to_create:
                self.repo.create_custom_parameter(p.id, p.model_dump(mode="json"))
            for c in cons_new:
                self.repo.create_custom_constraint(c.id, c.model_dump(mode="json"))
            self._invalidate()
        return {"dry_run": dry_run, "created_parameters": [p.id for p in to_create],
                "created_constraints": [c.id for c in cons_new], "skipped_unchanged": skipped,
                "warnings": ([f"{len(defn.non_exportable_constraints)} non-exportable constraint(s) "
                              "in the document were ignored"]
                             if defn.non_exportable_constraints else [])}


def _msg(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors())
