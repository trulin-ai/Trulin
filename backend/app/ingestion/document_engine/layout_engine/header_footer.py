"""Header and Footer Detection & Separation for multi-page documents."""

from __future__ import annotations

import re
from collections import Counter
from typing import List, Tuple

from app.ingestion.document_engine.schema import CanonicalBlock, CanonicalPage

_PAGE_NUM_TRAILER_RE = re.compile(
    r"(?:\b[A-Z0-9]{2,}[-A-Za-z0-9(),/]*\s+)?\bPage\s+\d+(?:\s+of\s+\d+)?(?:\s+Document\s+[A-Z0-9-]+)?\s*$",
    re.IGNORECASE,
)
_STANDALONE_PAGE_RE = re.compile(r"^(?:Page\s+)?\d+(?:\s+of\s+\d+)?$", re.IGNORECASE)
_WATERMARK_RE = re.compile(r"^(?:CONFIDENTIAL|DRAFT|INTERNAL\s+USE\s+ONLY|DO\s+NOT\s+DISTRIBUTE|SAMPLE|COPY)$", re.IGNORECASE)


def _normalize_hf_key(text: str) -> str:
    s = re.sub(r"\b\d+\b", "#", (text or "").strip())
    return re.sub(r"\s+", " ", s).lower()


class HeaderFooterDetector:
    """Detects repeated page headers/footers and page-number footers, separating them from body blocks."""

    @classmethod
    def separate(cls, pages: List[CanonicalPage]) -> Tuple[List[str], List[str]]:
        if not pages:
            return [], []

        # 1. Collect candidate top/bottom lines across pages
        top_counts: Counter[str] = Counter()
        bot_counts: Counter[str] = Counter()
        for page in pages:
            if not page.blocks:
                continue
            first_txt = page.blocks[0].text.strip()
            last_txt = page.blocks[-1].text.strip()
            if len(first_txt) <= 140:
                top_counts[_normalize_hf_key(first_txt)] += 1
            if len(last_txt) <= 140:
                bot_counts[_normalize_hf_key(last_txt)] += 1

        min_repeat = 2 if len(pages) >= 2 else 999
        repeated_tops = {k for k, v in top_counts.items() if v >= min_repeat}
        repeated_bots = {k for k, v in bot_counts.items() if v >= min_repeat}

        detected_headers: List[str] = []
        detected_footers: List[str] = []

        for page in pages:
            if not page.blocks:
                continue

            # Check leading block as repeated header
            if page.blocks and _normalize_hf_key(page.blocks[0].text) in repeated_tops:
                hdr = page.blocks.pop(0).text.strip()
                if hdr not in page.headers:
                    page.headers.append(hdr)
                if hdr not in detected_headers:
                    detected_headers.append(hdr)

            # Check trailing block as repeated footer or standalone page number
            if page.blocks:
                last_blk = page.blocks[-1]
                last_txt = last_blk.text.strip()
                if _normalize_hf_key(last_txt) in repeated_bots or _STANDALONE_PAGE_RE.match(last_txt):
                    ftr = page.blocks.pop().text.strip()
                    if ftr not in page.footers:
                        page.footers.append(ftr)
                    if ftr not in detected_footers:
                        detected_footers.append(ftr)

            # Strip inline trailing footer tokens (e.g. "...terms, EA20261Agr(...) Page 1 of 5 Document X20-12301")
            if page.blocks:
                tail_blk = page.blocks[-1]
                m = _PAGE_NUM_TRAILER_RE.search(tail_blk.text)
                if m:
                    ftr_fragment = m.group(0).strip()
                    cleaned = tail_blk.text[: m.start()].rstrip(" ,")
                    if cleaned:
                        tail_blk.text = cleaned
                    if ftr_fragment not in page.footers:
                        page.footers.append(ftr_fragment)
                    if ftr_fragment not in detected_footers:
                        detected_footers.append(ftr_fragment)

            # Tag watermark / stamp decoration blocks
            for blk in list(page.blocks):
                if _WATERMARK_RE.match((blk.text or "").strip()):
                    blk.decoration = True
                    blk.furniture = True

            page.text = "\n\n".join(b.text for b in page.blocks if b.text and not b.decoration)

        return detected_headers, detected_footers
