"""Canonical Document JSON Artifact Storage (atomic, non-destructive, versioned, hash+parser_version aware)."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Optional

from app.ingestion.document_engine.schema import CanonicalDocument

logger = logging.getLogger(__name__)

CANONICAL_ARTIFACTS_DIR = Path(__file__).resolve().parents[3] / "storage" / "artifacts" / "canonical"
_SAFE_DOC_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def _validate_document_id(document_id: str) -> str:
    """Validate canonical document ID as a safe single path component (no traversal/separators)."""
    doc_id = str(document_id or "").strip()
    if not doc_id or ".." in doc_id or not _SAFE_DOC_ID_RE.fullmatch(doc_id):
        raise ValueError(f"Invalid canonical document_id: {document_id!r}")
    return doc_id


def _validate_version(version: int) -> int:
    """Validate that a canonical artifact version is a positive integer."""
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError(f"Canonical document version must be a positive integer, got {version!r}")
    return version


def _atomic_write_text(path: Path, payload: str) -> None:
    """Atomically write UTF-8 text via unique same-directory temp file, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            fd_path = tmp.name
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(fd_path, path)
        fd_path = None
        if hasattr(os, "O_DIRECTORY"):
            dir_fd = os.open(str(path.parent), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        if fd_path is not None:
            try:
                os.unlink(fd_path)
            except OSError:
                pass


class CanonicalDocumentStore:
    """Persists and loads CanonicalDocument JSON files with atomic writes and explicit latest promotion."""

    def __init__(self, base_dir: Path = CANONICAL_ARTIFACTS_DIR) -> None:
        self.base_dir = Path(base_dir)

    def _safe_doc_dir(self, document_id: str) -> Path:
        doc_id = _validate_document_id(document_id)
        base_resolved = self.base_dir.resolve()
        target = (self.base_dir / doc_id).resolve()
        if target == base_resolved or not target.is_relative_to(base_resolved):
            raise ValueError(f"Canonical document path escapes base directory: {document_id!r}")
        return target

    def _version_path(self, document_id: str, version: int) -> Path:
        ver = _validate_version(version)
        return self._safe_doc_dir(document_id) / f"v{ver}_canonical.json"

    def _latest_path(self, document_id: str) -> Path:
        return self._safe_doc_dir(document_id) / "latest_canonical.json"

    def _working_copies_dir(self, document_id: str) -> Path:
        doc_dir = self._safe_doc_dir(document_id)
        wc_dir = (doc_dir / "working_copies").resolve()
        if wc_dir == doc_dir or not wc_dir.is_relative_to(doc_dir):
            raise ValueError("Working-copy directory escapes document directory.")
        return wc_dir

    def _working_copy_path(self, document_id: str, copy_id: int) -> Path:
        cid = _validate_version(copy_id)
        return self._working_copies_dir(document_id) / f"w{cid}_canonical.json"

    def save_working_copy(self, doc: CanonicalDocument, document_id: str, copy_id: int = 1) -> Path:
        """Atomically persist an editable working copy strictly outside verified canonical paths."""
        doc_id = _validate_document_id(document_id)
        cid = _validate_version(copy_id)
        doc.document_id = doc_id
        payload = doc.model_dump_json(indent=2)
        target = self._working_copy_path(doc_id, cid)
        _atomic_write_text(target, payload)
        return target

    def load_working_copy(self, document_id: str, copy_id: int) -> Optional[CanonicalDocument]:
        try:
            target = self._working_copy_path(document_id, copy_id)
        except ValueError:
            return None
        if not target.exists():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return CanonicalDocument.model_validate(data)
        except Exception as exc:
            logger.warning("Failed to load working copy %s: %s", target, exc)
            return None

    def list_working_copies(self, document_id: str) -> list[int]:
        try:
            wc_dir = self._working_copies_dir(document_id)
        except ValueError:
            return []
        if not wc_dir.exists():
            return []
        copies: list[int] = []
        for p in wc_dir.glob("w*_canonical.json"):
            stem = p.stem.split("_")[0]
            if stem.startswith("w") and stem[1:].isdigit():
                copies.append(int(stem[1:]))
        return sorted(copies)

    def save(
        self,
        doc: CanonicalDocument,
        document_id: str,
        version: int = 1,
        *,
        update_latest: bool = True,
    ) -> Path:
        doc_id = _validate_document_id(document_id)
        ver = _validate_version(version)
        doc.document_id = doc_id
        payload = doc.model_dump_json(indent=2)
        v_path = self._version_path(doc_id, ver)
        _atomic_write_text(v_path, payload)
        if update_latest:
            _atomic_write_text(self._latest_path(doc_id), payload)
        return v_path

    def promote_latest(self, document_id: str, version: int) -> Path:
        """Atomically promote an already-persisted versioned canonical artifact to latest_canonical.json."""
        doc_id = _validate_document_id(document_id)
        ver = _validate_version(version)
        v_path = self._version_path(doc_id, ver)
        if not v_path.exists():
            raise FileNotFoundError(f"Canonical artifact not found: {v_path}")
        payload = v_path.read_text(encoding="utf-8")
        loaded = CanonicalDocument.model_validate(json.loads(payload))
        if str(loaded.document_id) != doc_id:
            raise ValueError("Canonical artifact document_id mismatch during promotion.")
        latest_path = self._latest_path(doc_id)
        _atomic_write_text(latest_path, payload)
        return latest_path

    def load(self, document_id: str, version: Optional[int] = None) -> Optional[CanonicalDocument]:
        try:
            target = (
                self._version_path(document_id, version)
                if version is not None
                else self._latest_path(document_id)
            )
        except ValueError:
            return None
        if not target.exists():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            return CanonicalDocument.model_validate(data)
        except Exception as exc:
            logger.warning("Failed to load canonical document %s: %s", target, exc)
            return None

    def load_if_fresh(
        self,
        document_id: str,
        content_hash: Optional[str] = None,
        parser_version: Optional[str] = None,
    ) -> Optional[CanonicalDocument]:
        """Return cached CanonicalDocument only if content_hash and parser_version match."""
        doc = self.load(document_id)
        if doc is None:
            return None
        if content_hash and doc.metadata.content_hash != content_hash:
            return None
        if parser_version and doc.processing.parser_version != parser_version:
            return None
        return doc

    def list_versions(self, document_id: str) -> list[int]:
        try:
            doc_dir = self._safe_doc_dir(document_id)
        except ValueError:
            return []
        if not doc_dir.exists():
            return []
        versions: list[int] = []
        for p in doc_dir.glob("v*_canonical.json"):
            stem = p.stem.split("_")[0]
            if stem.startswith("v") and stem[1:].isdigit():
                versions.append(int(stem[1:]))
        return sorted(versions)


default_canonical_store = CanonicalDocumentStore()
