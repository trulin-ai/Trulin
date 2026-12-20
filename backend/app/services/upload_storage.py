"""Content-addressed local upload storage. Keep the root on a durable volume."""
import hashlib
import os
from pathlib import Path
import re
import tempfile
from uuid import UUID


class LocalUploads:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, document_id, digest):
        if not re.fullmatch("[0-9a-f]{64}", digest or ""):
            raise ValueError("Invalid upload digest")
        return self.root / str(UUID(str(document_id))) / "sha256" / digest

    def load(self, document_id, digest):
        path = self._path(document_id, digest)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Stored upload failed integrity verification")
        return data

    def put(self, document_id, data):
        digest = hashlib.sha256(data).hexdigest()
        path = self._path(document_id, digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            try:
                temp.write(data)
                temp.flush()
                os.fsync(temp.fileno())
                try:
                    os.link(temp.name, path)
                except FileExistsError:
                    pass
            finally:
                temp.close()
                os.unlink(temp.name)
        self.load(document_id, digest)
        return digest
