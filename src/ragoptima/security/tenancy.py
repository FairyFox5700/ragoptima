"""Tenant isolation for resources.

* New platform resources (jobs, API keys, audit events, connection settings) carry a
  ``tenant_id`` column and every query filters on it.
* Legacy single-tenant resources (studies, evaluations) are mapped to tenants through the
  ``resource_owners`` table. A resource without a row belongs to the ``default`` tenant.
* :meth:`TenantGuard.check_path_params` resolves ``study_id`` / ``evaluation_id`` / ``job_id``
  from the URL and answers **404** (not 403) for other tenants' resources so existence is not
  disclosed. Platform admins (bootstrap key / disabled-auth mode) bypass the check.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy.exc import IntegrityError

from ragoptima.persistence.db import Database
from ragoptima.persistence.models import EvaluationRow
from ragoptima.persistence.platform_models import DEFAULT_TENANT, JobRow, ResourceOwnerRow
from ragoptima.security.auth import AuthError, Principal


class TenantGuard:
    def __init__(self, db: Database) -> None:
        self.db = db

    def assign(self, resource_type: str, resource_id: str, tenant_id: str) -> None:
        try:
            with self.db.session() as ses:
                if ses.get(ResourceOwnerRow, (resource_type, resource_id)) is None:
                    ses.add(ResourceOwnerRow(resource_type=resource_type, resource_id=resource_id,
                                             tenant_id=tenant_id))
        except IntegrityError:  # concurrent identical assignment
            pass

    def owner_of(self, resource_type: str, resource_id: str) -> str | None:
        """Owning tenant, ``None`` if the resource does not exist (jobs/evaluations only)."""
        with self.db.session() as ses:
            if resource_type == "job":
                job = ses.get(JobRow, resource_id)
                return job.tenant_id if job else None
            if resource_type == "evaluation":
                direct = ses.get(ResourceOwnerRow, ("evaluation", resource_id))
                if direct is not None:
                    return direct.tenant_id
                ev = ses.get(EvaluationRow, resource_id)
                if ev is None:
                    return None
                if ev.study_id is None:
                    return DEFAULT_TENANT
                resource_type, resource_id = "study", ev.study_id
            row = ses.get(ResourceOwnerRow, (resource_type, resource_id))
            return row.tenant_id if row else DEFAULT_TENANT

    def check_path_params(self, principal: Principal, params: Mapping[str, Any],
                          query: Mapping[str, str] | None = None) -> None:
        if principal.platform_admin:
            return
        for pname, rtype in (("study_id", "study"), ("evaluation_id", "evaluation"),
                             ("job_id", "job")):
            rid = params.get(pname)
            if rid is None:
                continue
            owner = self.owner_of(rtype, str(rid))
            if owner is not None and owner != principal.tenant_id:
                raise AuthError(404, "not_found", f"{rtype} {rid!r} not found")
        if query and query.get("study_id"):
            owner = self.owner_of("study", query["study_id"])
            if owner != principal.tenant_id:
                raise AuthError(404, "not_found", f"study {query['study_id']!r} not found")
