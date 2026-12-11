"""Document Hierarchy Reconstruction using a heading/indentation stack."""

from __future__ import annotations

from typing import List, Tuple

from app.ingestion.document_engine.schema import CanonicalBlock, CanonicalBlockType


class StructureBuilder:
    """Builds parent_id and children_ids links across headings, lists, paragraphs, and tables."""

    @staticmethod
    def build_hierarchy(blocks: List[CanonicalBlock]) -> List[CanonicalBlock]:
        stack: List[Tuple[int, CanonicalBlock]] = []

        for blk in blocks:
            blk.children_ids = []
            if blk.block_type == CanonicalBlockType.HEADING:
                lvl = blk.heading_level or 2
                while stack and stack[-1][0] >= lvl:
                    stack.pop()
                if stack:
                    parent = stack[-1][1]
                    blk.parent_id = parent.id
                    parent.children_ids.append(blk.id)
                else:
                    blk.parent_id = None
                stack.append((lvl, blk))
            else:
                if stack:
                    parent = stack[-1][1]
                    blk.parent_id = parent.id
                    parent.children_ids.append(blk.id)
                else:
                    blk.parent_id = None

        return blocks
