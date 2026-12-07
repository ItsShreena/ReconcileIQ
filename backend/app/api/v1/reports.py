from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require_workspace_roles
from app.db.base import get_db
from app.models.reconciliation import WorkspaceRole
from app.schemas.reconciliation import ReconciliationSummaryDTO
from app.services.reporting_policy import build_content_disposition
from app.services.reporting_service import (
    get_workspace_reconciliation_summary,
    stream_workspace_report_csv,
)

router = APIRouter(tags=["Reports"])


@router.get("/reports/summary", response_model=ReconciliationSummaryDTO)
def get_reconciliation_summary(
    date_from: str | None = Query(default=None, max_length=64),
    date_to: str | None = Query(default=None, max_length=64),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> ReconciliationSummaryDTO:
    try:
        return get_workspace_reconciliation_summary(
            db,
            workspace=ctx.workspace,
            date_from=date_from,
            date_to=date_to,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc


@router.get("/reports/export.csv")
def export_reconciliation_csv(
    scope: Literal["full", "matched", "unmatched", "review"] = Query(default="full"),
    date_from: str | None = Query(default=None, max_length=64),
    date_to: str | None = Query(default=None, max_length=64),
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.OWNER,
            WorkspaceRole.ACCOUNTANT,
            WorkspaceRole.REVIEWER,
        )
    ),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    try:
        filename, chunks = stream_workspace_report_csv(
            db,
            workspace=ctx.workspace,
            scope=scope,
            date_from=date_from,
            date_to=date_to,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return StreamingResponse(
        chunks,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": build_content_disposition(filename),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
