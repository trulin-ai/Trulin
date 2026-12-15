"""Canonical Document JSON Artifact Storage (non-destructive, versioned, hash+parser_version aware)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from app.ingestion.document_engine.schema import CanonicalDocument

logger = logging.getLogger(__name__)

CANONICAL_ARTIFACTS_DIR = Path(__file__).resolve().parents[3] / "storage" / "artifacts" / "canonical"


class CanonicalDocumentStore:
    """Persists and loads CanonicalDocument JSON files with (content_hash, parser_version) invalidation."""

    def __init__(self, base_dir: Path = CANONICAL_ARTIFACTS_DIR) -> None:
        self.base_dir = Path(base_dir)

    def _version_path(self, document_id: str, version: int) -> Path:
        return self.base_dir / str(document_id) / f"v{version}_canonical.json"

    def _latest_path(self, document_id: str) -> Path:
        return self.base_dir / str(document_id) / "latest_canonical.json"

    def save(self, doc: CanonicalDocument, document_id: str, version: int = 1) -> Path:
        doc.document_id = str(document_id)
        doc_dir = self.base_dir / str(document_id)
        doc_dir.mkdir(parents=True, exist_ok=True)
        payload = doc.model_dump_json(indent=2)
        v_path = self._version_path(document_id, version)
        v_path.write_text(payload, encoding="utf-8")
        self._latest_path(document_id).write_text(payload, encoding="utf-8")
        return v_path

    def load(self, document_id: str, version: Optional[int] = None) -> Optional[CanonicalDocument]:
        target = self._version_path(document_id, version) if version is not None else self._latest_path(document_id)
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
        doc_dir = self.base_dir / str(document_id)
        if not doc_dir.exists():
            return []
        versions: list[int] = []
        for p in doc_dir.glob("v*_canonical.json"):
            stem = p.stem.split("_")[0]
            if stem.startswith("v") and stem[1:].isdigit():
                versions.append(int(stem[1:]))
        return sorted(versions)


default_canonical_store = CanonicalDocumentStore()
