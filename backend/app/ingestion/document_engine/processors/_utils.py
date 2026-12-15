"""Shared decoding, hashing, and title helpers for document_engine processors."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional, Tuple


def decode_text_bytes(raw_bytes: bytes) -> Tuple[str, str]:
    """Decode bytes using common encodings; returns (text, encoding)."""
    for enc in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace"), "utf-8-replace"


def infer_title(filename: str, title: Optional[str] = None) -> str:
    if title and title.strip():
        return title.replace("\x00", "").strip()
    stem = (filename or "Document").rsplit(".", 1)[0]
    return stem.replace("-", " ").replace("_", " ").replace("\x00", "").strip() or "Document"


def sha256_hex(raw_bytes: bytes) -> str:
    return hashlib.sha256(raw_bytes or b"").hexdigest()


def convert_via_libreoffice(raw_bytes: bytes, src_ext: str, target_ext: str) -> Optional[bytes]:
    """
    Convert legacy binary Office formats (.doc -> .docx, .ppt -> .pptx, .xls -> .xlsx)
    using headless LibreOffice if available locally. Preserves original bytes on caller.
    """
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        src_path = tmp / f"input.{src_ext.lstrip('.')}"
        src_path.write_bytes(raw_bytes)
        try:
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", target_ext.lstrip("."), "--outdir", str(tmp), str(src_path)],
                capture_output=True,
                timeout=45,
                check=False,
            )
            if proc.returncode != 0:
                return None
            out_path = tmp / f"input.{target_ext.lstrip('.')}"
            return out_path.read_bytes() if out_path.exists() else None
        except Exception:
            return None
