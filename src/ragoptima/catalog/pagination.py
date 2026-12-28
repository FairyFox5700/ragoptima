"""Shared pagination / sorting helpers for list endpoints."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class PageParams(BaseModel):
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    offset: int = Field(default=0, ge=0)
    sort: str | None = None
    order: Literal["asc", "desc"] = "asc"


def page_of(items: Sequence[Any], total: int, params: PageParams, sort: str | None = None) -> dict[str, Any]:
    return {"total": total, "limit": params.limit, "offset": params.offset,
            "sort": sort or params.sort, "order": params.order, "items": list(items)}


def paginate_list[T](items: Sequence[T], params: PageParams, *,
                    sort_keys: dict[str, Callable[[T], Any]], default_sort: str) -> dict[str, Any]:
    """In-memory sort + slice (for lists already filtered in Python). Raises ``ValueError`` listing
    the allowed keys when ``params.sort`` is not whitelisted."""
    key = params.sort or default_sort
    if key not in sort_keys:
        raise ValueError(f"cannot sort by {key!r}; choose from {sorted(sort_keys)}")
    ordered = sorted(items, key=sort_keys[key], reverse=params.order == "desc")
    return page_of(ordered[params.offset:params.offset + params.limit], len(ordered), params, key)
