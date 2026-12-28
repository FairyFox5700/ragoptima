"""Shared FastAPI dependencies."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from ragoptima.catalog.container import Catalog
from ragoptima.catalog.pagination import MAX_LIMIT, PageParams


def get_catalog(request: Request) -> Catalog:
    return request.app.state.catalog  # type: ignore[no-any-return]


def require_key(request: Request) -> None:
    key = request.app.state.settings.api_key
    if key and request.headers.get("X-API-Key") != key:
        raise HTTPException(status_code=401, detail="missing or invalid X-API-Key")


def page_params(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    sort: Annotated[str | None, Query(max_length=64)] = None,
    order: Literal["asc", "desc"] = "asc",
) -> PageParams:
    return PageParams(limit=limit, offset=offset, sort=sort, order=order)


Cat = Annotated[Catalog, Depends(get_catalog)]
Paging = Annotated[PageParams, Depends(page_params)]
AuthDeps = [Depends(require_key)]


def export_response(fmt: str, content: str, raw: bool, stem: str) -> Response:
    if raw:
        media = "application/json" if fmt == "json" else (
            "text/csv" if fmt == "csv" else "application/x-ndjson" if fmt == "jsonl"
            else "application/yaml")
        return PlainTextResponse(content, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{stem}.{fmt}"'})
    return JSONResponse({"format": fmt, "filename": f"{stem}.{fmt}", "content": content})
