from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from app.core.config import Settings

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


class StorageConfigurationError(RuntimeError):
    """Raised when persistent local storage is misconfigured or unwritable."""


class StorageKeyValidationError(ValueError):
    """Raised on unsafe object keys, symlinks, path traversal, or cross-workspace access."""


class StorageArtifactNotFoundError(FileNotFoundError):
    """Raised when an expected raw CSV artifact does not exist in storage."""


class StorageIntegrityError(RuntimeError):
    """Raised when stored CSV bytes fail SHA-256 integrity verification."""


@dataclass(frozen=True)
class StoredImportArtifact:
    backend: str
    bucket: str | None
    object_key: str
    sha256: str
    size_bytes: int
    encryption: str
    created_new: bool = True


def sanitize_upload_filename(raw_filename: str | None, *, fallback: str = "upload.csv") -> str:
    """Strip directory traversal components and unsafe characters from user filenames."""
    base = Path((raw_filename or "").replace("\\", "/")).name.strip()
    if not base:
        return fallback
    sanitized = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not sanitized:
        return fallback
    if not sanitized.lower().endswith(".csv"):
        sanitized = f"{sanitized}.csv"
    return sanitized[:180]


def build_workspace_import_key(
    *,
    workspace_id: uuid.UUID,
    source_type: str,
    file_sha256: str,
    filename: str,
    now: datetime | None = None,
) -> str:
    """Build deterministic tenant-prefixed storage key for raw CSV imports."""
    ts = now or datetime.now(timezone.utc)
    safe_source = "bank_statement" if source_type == "bank_statement" else "ledger"
    safe_name = sanitize_upload_filename(filename)
    return (
        f"workspaces/{workspace_id}/imports/{safe_source}/"
        f"{ts.year:04d}/{ts.month:02d}/{file_sha256[:16]}_{safe_name}"
    )


def validate_workspace_object_key(workspace_id: uuid.UUID, object_key: str) -> str:
    """Prevent path traversal, backslashes, and enforce tenant key-prefix isolation."""
    if "\\" in object_key or "\x00" in object_key:
        raise StorageKeyValidationError("Invalid object storage key.")
    normalized = object_key.strip().lstrip("/")
    parts = normalized.split("/")
    if not normalized or any(part in ("", ".", "..") for part in parts):
        raise StorageKeyValidationError("Invalid object storage key.")
    expected_prefix = f"workspaces/{workspace_id}/"
    if not normalized.startswith(expected_prefix):
        raise StorageKeyValidationError("Object key violates workspace tenant prefix isolation.")
    return normalized


class ImportStorageBackend(Protocol):
    backend_name: str

    def put_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        source_type: str,
        filename: str,
        raw_bytes: bytes,
        file_sha256: str | None = None,
        now: datetime | None = None,
    ) -> StoredImportArtifact: ...

    def get_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        object_key: str,
        expected_sha256: str | None = None,
    ) -> bytes: ...

    def delete_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        object_key: str,
    ) -> bool: ...


class LocalMemoryImportStorage:
    """In-memory tenant-isolated artifact store for fast dev/test runs."""

    backend_name = "local_memory"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._objects: dict[str, bytes] = {}

    def put_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        source_type: str,
        filename: str,
        raw_bytes: bytes,
        file_sha256: str | None = None,
        now: datetime | None = None,
    ) -> StoredImportArtifact:
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if file_sha256 is not None and file_sha256 != digest:
            raise StorageIntegrityError("CSV bytes SHA-256 mismatch before persistence.")
        key = build_workspace_import_key(
            workspace_id=workspace_id,
            source_type=source_type,
            file_sha256=digest,
            filename=filename,
            now=now,
        )
        validate_workspace_object_key(workspace_id, key)
        with self._lock:
            existed_before = key in self._objects
            self._objects[key] = raw_bytes
        return StoredImportArtifact(
            backend=self.backend_name,
            bucket=None,
            object_key=key,
            sha256=digest,
            size_bytes=len(raw_bytes),
            encryption="in_memory_ephemeral",
            created_new=not existed_before,
        )

    def get_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        object_key: str,
        expected_sha256: str | None = None,
    ) -> bytes:
        safe_key = validate_workspace_object_key(workspace_id, object_key)
        with self._lock:
            data = self._objects.get(safe_key)
        if data is None:
            raise StorageArtifactNotFoundError(
                f"CSV artifact '{safe_key}' not found in in-memory storage."
            )
        if expected_sha256 is not None:
            actual_digest = hashlib.sha256(data).hexdigest()
            if actual_digest != expected_sha256:
                raise StorageIntegrityError("Stored CSV checksum verification failed.")
        return data

    def delete_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        object_key: str,
    ) -> bool:
        safe_key = validate_workspace_object_key(workspace_id, object_key)
        with self._lock:
            return self._objects.pop(safe_key, None) is not None

    def get_bytes_for_test(self, object_key: str) -> bytes | None:
        with self._lock:
            return self._objects.get(object_key)


class LocalFilesystemImportStorage:
    """Persistent local filesystem CSV store with atomic writes, workspace isolation, and SHA-256 verification."""

    backend_name = "local_filesystem"

    def __init__(self, *, root_dir: str | Path) -> None:
        raw_str = str(root_dir).strip() if root_dir is not None else ""
        if not raw_str or "\x00" in raw_str:
            raise StorageConfigurationError(
                "LOCAL_STORAGE_PATH must be a non-empty directory path."
            )
        try:
            resolved_root = Path(raw_str).expanduser().resolve()
            resolved_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageConfigurationError(
                f"Unable to initialize LOCAL_STORAGE_PATH '{raw_str}': {exc}"
            ) from exc
        if not resolved_root.is_dir():
            raise StorageConfigurationError(
                f"LOCAL_STORAGE_PATH '{resolved_root}' is not a directory."
            )
        self.root_dir = resolved_root

    def _resolve_safe_path(
        self,
        workspace_id: uuid.UUID,
        object_key: str,
    ) -> tuple[str, Path]:
        safe_key = validate_workspace_object_key(workspace_id, object_key)
        workspace_root = (self.root_dir / "workspaces" / str(workspace_id)).resolve()
        candidate = (self.root_dir / safe_key).resolve()

        if not candidate.is_relative_to(self.root_dir) or not candidate.is_relative_to(
            workspace_root
        ):
            raise StorageKeyValidationError(
                "Resolved storage path escapes workspace root boundary."
            )

        # Reject symlinks along any path component inside root_dir
        cur = self.root_dir
        for part in Path(safe_key).parts:
            cur = cur / part
            if cur.exists() and cur.is_symlink():
                raise StorageKeyValidationError(
                    "Symlink path components are forbidden in CSV storage."
                )

        return safe_key, candidate

    def put_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        source_type: str,
        filename: str,
        raw_bytes: bytes,
        file_sha256: str | None = None,
        now: datetime | None = None,
    ) -> StoredImportArtifact:
        digest = hashlib.sha256(raw_bytes).hexdigest()
        if file_sha256 is not None and file_sha256 != digest:
            raise StorageIntegrityError("CSV bytes SHA-256 mismatch before persistence.")

        key = build_workspace_import_key(
            workspace_id=workspace_id,
            source_type=source_type,
            file_sha256=digest,
            filename=filename,
            now=now,
        )
        safe_key, target = self._resolve_safe_path(workspace_id, key)
        existed_before = target.exists()

        tmp_path: Path | None = None
        try:
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=target.parent,
                    prefix=".tmp_import_",
                    suffix=".part",
                    delete=False,
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    tmp_file.write(raw_bytes)
                    tmp_file.flush()
                    os.fsync(tmp_file.fileno())

                staged_bytes = tmp_path.read_bytes()
                staged_digest = hashlib.sha256(staged_bytes).hexdigest()
                if staged_digest != digest or len(staged_bytes) != len(raw_bytes):
                    raise StorageIntegrityError(
                        "Staged CSV temporary file failed pre-replace SHA-256 verification."
                    )

                try:
                    os.chmod(tmp_path, 0o640)
                except OSError:
                    pass

                os.replace(tmp_path, target)
                tmp_path = None

                persisted_bytes = target.read_bytes()
            except OSError as exc:
                raise StorageConfigurationError(
                    f"Failed to persist CSV artifact to local filesystem: {exc}"
                ) from exc

            persisted_digest = hashlib.sha256(persisted_bytes).hexdigest()
            if persisted_digest != digest or len(persisted_bytes) != len(raw_bytes):
                if not existed_before:
                    try:
                        target.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise StorageIntegrityError(
                    "Persisted CSV failed post-write SHA-256 integrity verification."
                )
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        return StoredImportArtifact(
            backend=self.backend_name,
            bucket=None,
            object_key=safe_key,
            sha256=digest,
            size_bytes=len(raw_bytes),
            encryption="local_volume_atomic",
            created_new=not existed_before,
        )

    def get_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        object_key: str,
        expected_sha256: str | None = None,
    ) -> bytes:
        safe_key, target = self._resolve_safe_path(workspace_id, object_key)
        if target.is_symlink():
            raise StorageKeyValidationError("Symlink artifact access is forbidden.")
        if not target.exists() or not target.is_file():
            raise StorageArtifactNotFoundError(
                f"CSV artifact '{safe_key}' not found on local filesystem."
            )

        try:
            data = target.read_bytes()
        except OSError as exc:
            raise StorageConfigurationError(
                f"Failed to read CSV artifact from local filesystem: {exc}"
            ) from exc
        if expected_sha256 is not None:
            actual_digest = hashlib.sha256(data).hexdigest()
            if actual_digest != expected_sha256:
                raise StorageIntegrityError(
                    "Stored CSV artifact failed SHA-256 integrity verification."
                )
        return data

    def delete_csv_bytes(
        self,
        *,
        workspace_id: uuid.UUID,
        object_key: str,
    ) -> bool:
        safe_key, target = self._resolve_safe_path(workspace_id, object_key)
        if target.is_symlink():
            raise StorageKeyValidationError("Symlink artifact deletion is forbidden.")
        if not target.exists():
            return False
        if not target.is_file():
            raise StorageKeyValidationError(
                f"CSV artifact '{safe_key}' does not point to a regular file."
            )
        try:
            target.unlink()
        except OSError as exc:
            raise StorageConfigurationError(
                f"Failed to delete CSV artifact from local filesystem: {exc}"
            ) from exc
        return True


_default_local_storage = LocalMemoryImportStorage()


def get_import_storage(settings: Settings | None = None) -> ImportStorageBackend:
    if settings is None:
        from app.core.config import get_settings

        cfg = get_settings()
    else:
        cfg = settings
    if cfg.STORAGE_BACKEND == "local_filesystem":
        return LocalFilesystemImportStorage(root_dir=cfg.LOCAL_STORAGE_PATH)
    return _default_local_storage
