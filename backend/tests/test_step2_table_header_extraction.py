"""Step 2 tests: extraction-side table-header capture, readable_claim generation, and ambiguity quarantine."""

import uuid
from unittest.mock import patch

from app.core.config import settings
from app.extraction.extractors.deterministic_extractor import DeterministicSchemaExtractor
from app.ingestion.parsers.evidence_model import ParsedEvidenceUnit


ENV_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


def _table_unit(headers: list[str], cells: dict[str, str], raw_line: str, is_ambiguous: bool = False) -> ParsedEvidenceUnit:
    return ParsedEvidenceUnit(
        unit_id="u_tbl_1",
        envelope_id=ENV_ID,
        asset_id="asset-tbl-1",
        content_hash="hash-tbl-1",
        block_type="table_row",
        content_text=raw_line,
        column_headers=headers,
        cells=cells,
        structured_data={
            "table_id": "tbl_1",
            "columns": cells,
            "raw_row_line": raw_line,
            "is_ambiguous": is_ambiguous,
        },
        locator={"table_id": "tbl_1", "line_start": 5, "page": 12},
        hierarchical_context=["Hosting options"],
    )


def test_step2_captures_headers_and_readable_claim_when_unambiguous():
    raw_line = "| API Management | App Service Environment | SQL Managed Instance |"
    unit = _table_unit(
        headers=["Service", "Hosting", "Database"],
        cells={
            "Service": "API Management",
            "Hosting": "App Service Environment",
            "Database": "SQL Managed Instance",
        },
        raw_line=raw_line,
        is_ambiguous=False,
    )

    with patch.object(settings, "enable_table_header_readable_claims", True):
        claims = DeterministicSchemaExtractor.extract_from_unit(unit)

    assert len(claims) >= 1
    first = claims[0]
    assert first.table_headers == ["Service", "Hosting", "Database"]
    assert first.table_cells == ["API Management", "App Service Environment", "SQL Managed Instance"]
    assert first.readable_claim == "For API Management, Hosting is App Service Environment."
    assert first.review_reason is None
    assert first.evidence_text_span == raw_line


def test_step2_marks_unresolved_headers_as_ambiguous_without_inventing_claim():
    raw_line = "| API Management | App Service Environment |"
    unit = _table_unit(
        headers=["col_0", "col_1"],
        cells={"col_0": "API Management", "col_1": "App Service Environment"},
        raw_line=raw_line,
        is_ambiguous=False,
    )

    with patch.object(settings, "enable_table_header_readable_claims", True):
        claims = DeterministicSchemaExtractor.extract_from_unit(unit)

    assert len(claims) == 1
    c = claims[0]
    assert c.readable_claim is None
    assert c.review_reason == "unresolved_table_context"
    assert c.is_ambiguous is True
    assert c.ambiguity_reason == "UNRESOLVED_TABLE_CONTEXT"
    assert c.evidence_text_span == raw_line


def test_step2_feature_flag_off_preserves_legacy_output():
    raw_line = "| API Management | App Service Environment | SQL Managed Instance |"
    unit = _table_unit(
        headers=["Service", "Hosting", "Database"],
        cells={
            "Service": "API Management",
            "Hosting": "App Service Environment",
            "Database": "SQL Managed Instance",
        },
        raw_line=raw_line,
        is_ambiguous=False,
    )

    with patch.object(settings, "enable_table_header_readable_claims", False):
        claims = DeterministicSchemaExtractor.extract_from_unit(unit)

    assert len(claims) >= 1
    assert claims[0].readable_claim is None
    assert claims[0].table_headers == []
    assert claims[0].evidence_text_span == raw_line
