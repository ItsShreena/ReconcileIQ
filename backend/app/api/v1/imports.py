from __future__ import annotations

import json
import time
import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import WorkspaceContext, require_workspace_roles
from app.core.config import get_settings
from app.core.metrics import record_import_result
from app.db.base import get_db
from app.models.reconciliation import ImportSourceType, Statement, WorkspaceRole
from app.schemas.reconciliation import (
    CsvPreviewResponse,
    ImportRecordDTO,
)
from app.services.csv_ingestion import ingest_csv_statement
from app.services.normalization import CsvValidationError, preview_csv
from app.services.storage import (
    StorageArtifactNotFoundError,
    StorageConfigurationError,
    StorageIntegrityError,
    StorageKeyValidationError,
    build_workspace_import_key,
    get_import_storage,
    sanitize_upload_filename,
)

router = APIRouter(prefix="/imports", tags=["Imports"])

ALLOWED_CSV_MIME_TYPES = {
    "text/csv",
    "application/csv",
    "text/plain",
    "application/vnd.ms-excel",
    "",
}


def _classify_import_http_error(exc: HTTPException) -> str:
    detail_str = str(exc.detail or "")
    too_large_status = getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413)
    if exc.status_code == too_large_status:
        return "file_too_large"
    if exc.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY:
        return "csv_validation"
    if exc.status_code == status.HTTP_409_CONFLICT:
        if "duplicate import" in detail_str.lower():
            return "duplicate_import"
        return "explicit_id_conflict"
    if exc.status_code == status.HTTP_400_BAD_REQUEST:
        if "only .csv" in detail_str.lower():
            return "invalid_extension"
        if "unsupported file content type" in detail_str.lower():
            return "unsupported_content_type"
        return "invalid_mapping"
    return "unexpected_error"


async def _read_validated_csv_bytes(file: UploadFile) -> tuple[str, bytes]:
    raw_name = (file.filename or "").strip()
    if not raw_name.lower().endswith(".csv"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .csv files are accepted.",
        )

    safe_filename = sanitize_upload_filename(raw_name)

    content_type = (file.content_type or "").lower().split(";")[0].strip()
    if content_type not in ALLOWED_CSV_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file content type: {content_type!r}.",
        )

    max_bytes = get_settings().MAX_CSV_UPLOAD_BYTES
    chunks: list[bytes] = []
    total_bytes = 0
    while True:
        chunk = await file.read(65_536)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=getattr(status, "HTTP_413_CONTENT_TOO_LARGE", 413),
                detail=f"CSV file exceeds maximum size limit of {max_bytes} bytes.",
            )
        chunks.append(chunk)

    return safe_filename, b"".join(chunks)


def _to_import_dto(stmt: Statement) -> ImportRecordDTO:
    return ImportRecordDTO(
        id=stmt.id,
        source_type=stmt.source_type.value,  # type: ignore[arg-type]
        filename=stmt.filename,
        source_stream=stmt.source_stream,
        file_sha256=stmt.file_sha256,
        file_size_bytes=stmt.file_size_bytes,
        row_count=stmt.row_count,
        duplicate_rows_skipped=stmt.duplicate_rows_skipped,
        status=stmt.status.value,  # type: ignore[arg-type]
        error_summary=stmt.error_summary,
        created_at=stmt.created_at,
    )


@router.post("/preview", response_model=CsvPreviewResponse)
async def preview_csv_import(
    source_type: ImportSourceType = Form(default=ImportSourceType.BANK_STATEMENT),
    file: UploadFile = File(...),  # noqa: B008
    _ctx: WorkspaceContext = Depends(
        require_workspace_roles(WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT)
    ),
) -> CsvPreviewResponse:
    safe_filename, raw_bytes = await _read_validated_csv_bytes(file)
    try:
        result = preview_csv(
            raw_bytes=raw_bytes,
            max_bytes=get_settings().MAX_CSV_UPLOAD_BYTES,
            source_type=source_type.value,  # type: ignore[arg-type]
        )
    except CsvValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=exc.message,
        ) from exc

    return CsvPreviewResponse(
        filename=safe_filename,
        headers=result.headers,
        sample_rows=result.sample_rows,
        suggested_mapping=result.suggested_mapping,
        detected_row_count=result.detected_row_count,
    )


@router.post("", response_model=ImportRecordDTO, status_code=status.HTTP_201_CREATED)
async def create_csv_import(
    source_type: ImportSourceType = Form(...),
    column_mapping_json: str = Form(...),
    source_stream: str | None = Form(default=None, max_length=128),
    file: UploadFile = File(...),  # noqa: B008
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT)
    ),
    db: Session = Depends(get_db),
) -> ImportRecordDTO:
    started = time.perf_counter()
    source_value = source_type.value
    try:
        try:
            parsed_mapping = json.loads(column_mapping_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="column_mapping_json must be a valid JSON object.",
            ) from exc

        if not isinstance(parsed_mapping, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in parsed_mapping.items()
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="column_mapping_json must map target field names to CSV column strings.",
            )

        safe_filename, raw_bytes = await _read_validated_csv_bytes(file)
        settings = get_settings()

        def _archive_statement(stmt: Statement):
            storage = get_import_storage(settings)
            return storage.put_csv_bytes(
                workspace_id=ctx.workspace.id,
                source_type=source_value,
                filename=stmt.filename,
                raw_bytes=raw_bytes,
                file_sha256=stmt.file_sha256,
                now=stmt.created_at,
            )

        def _rollback_statement_archive(artifact) -> None:
            if not getattr(artifact, "created_new", False):
                return
            storage = get_import_storage(settings)
            storage.delete_csv_bytes(
                workspace_id=ctx.workspace.id,
                object_key=artifact.object_key,
            )

        try:
            statement = ingest_csv_statement(
                db,
                workspace=ctx.workspace,
                user_id=ctx.user.id,
                source_type=source_type,
                filename=safe_filename,
                raw_bytes=raw_bytes,
                column_mapping=parsed_mapping,
                source_stream=source_stream,
                archive_fn=_archive_statement,
                rollback_archive_fn=_rollback_statement_archive,
            )
        except (
            StorageConfigurationError,
            StorageIntegrityError,
            StorageKeyValidationError,
        ) as exc:
            record_import_result(
                source_type=source_value,
                outcome="failed",
                duration_seconds=time.perf_counter() - started,
                error_category="storage_error",
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc
    except HTTPException as exc:
        # Storage errors already recorded above before conversion to 503 HTTPException
        if not isinstance(
            exc.__cause__,
            (StorageConfigurationError, StorageIntegrityError, StorageKeyValidationError),
        ):
            record_import_result(
                source_type=source_value,
                outcome="failed",
                duration_seconds=time.perf_counter() - started,
                error_category=_classify_import_http_error(exc),
            )
        raise
    except Exception:
        record_import_result(
            source_type=source_value,
            outcome="failed",
            duration_seconds=time.perf_counter() - started,
            error_category="unexpected_error",
        )
        raise

    record_import_result(
        source_type=source_value,
        outcome="completed",
        duration_seconds=time.perf_counter() - started,
    )
    return _to_import_dto(statement)


@router.get("", response_model=list[ImportRecordDTO])
def list_imports(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> list[ImportRecordDTO]:
    statements = db.scalars(
        select(Statement)
        .where(Statement.workspace_id == ctx.workspace.id)
        .order_by(Statement.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return [_to_import_dto(stmt) for stmt in statements]


@router.get("/{statement_id}", response_model=ImportRecordDTO)
def get_import_detail(
    statement_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_roles()),
    db: Session = Depends(get_db),
) -> ImportRecordDTO:
    stmt = db.scalar(
        select(Statement).where(
            Statement.id == statement_id,
            Statement.workspace_id == ctx.workspace.id,
        )
    )
    if not stmt:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import not found.")
    return _to_import_dto(stmt)


@router.get("/{statement_id}/download")
def download_import_csv(
    statement_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(
        require_workspace_roles(
            WorkspaceRole.OWNER, WorkspaceRole.ACCOUNTANT, WorkspaceRole.REVIEWER
        )
    ),
    db: Session = Depends(get_db),
) -> Response:
    stmt = db.scalar(
        select(Statement).where(
            Statement.id == statement_id,
            Statement.workspace_id == ctx.workspace.id,
        )
    )
    if not stmt:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Import not found.")

    settings = get_settings()
    object_key = build_workspace_import_key(
        workspace_id=ctx.workspace.id,
        source_type=stmt.source_type.value,
        file_sha256=stmt.file_sha256,
        filename=stmt.filename,
        now=stmt.created_at,
    )
    try:
        storage = get_import_storage(settings)
        raw_bytes = storage.get_csv_bytes(
            workspace_id=ctx.workspace.id,
            object_key=object_key,
            expected_sha256=stmt.file_sha256,
        )
    except StorageArtifactNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except StorageKeyValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except StorageIntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except StorageConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    safe_download_name = sanitize_upload_filename(stmt.filename)
    return Response(
        content=raw_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_download_name}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
