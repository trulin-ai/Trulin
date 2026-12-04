"""Regression tests for Phase 1 ingestion optimization: bounded concurrency, section coalescing, and conflict bucketing."""

import asyncio
import uuid
import pytest

from app.extraction.models import CandidateClaim, ExtractionStrategyType
from app.extraction.pipeline import Layer5ExtractionPipeline, _coalesce_units_by_section
from app.extraction.unified_pipeline import UnifiedExtractionPipeline
from app.ingestion.envelope import CanonicalSourceEnvelope, SourceIntent
from app.ingestion.parsers.evidence_model import ParsedEvidenceResult, ParsedEvidenceUnit


TEST_ENVELOPE_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
TEST_ASSET_ID = "asset-1"


def _make_unit(uid: str, text: str, block_type: str = "prose", section: str = "General", page: int = 1, start: int = 0) -> ParsedEvidenceUnit:
    return ParsedEvidenceUnit(
        unit_id=uid,
        envelope_id=TEST_ENVELOPE_ID,
        asset_id=TEST_ASSET_ID,
        content_hash=f"hash-{uid}",
        block_type=block_type,
        content_text=text,
        section_path=[section],
        locator={"page": page},
        char_start=start,
        char_end=start + len(text),
    )


def _make_claim(cid: str, uid: str, text: str, subject: str, obj: str, ctype: str, strat: ExtractionStrategyType) -> CandidateClaim:
    return CandidateClaim(
        candidate_id=cid,
        envelope_id=TEST_ENVELOPE_ID,
        unit_id=uid,
        asset_id=TEST_ASSET_ID,
        content_hash=f"hash-{cid}",
        claim_text=text,
        evidence_text_span=text,
        subject=subject,
        predicate="must",
        object=obj,
        claim_type=ctype,
        extraction_strategy=strat,
        confidence=0.95,
    )


def test_section_coalescing_preserves_provenance_and_respects_boundaries():
    u1 = _make_unit("u1", "Rule one applies to refunds.", section="Refunds", page=1, start=0)
    u2 = _make_unit("u2", "Rule two applies to exchanges.", section="Refunds", page=1, start=29)
    u3 = _make_unit("u3", "Rule three applies to invoices.", section="Invoices", page=2, start=60)
    u4 = _make_unit("u4", "ColA | ColB", block_type="table_row", section="Invoices", page=2, start=92)
    items = [
        (0, u1, ExtractionStrategyType.LLM_SEMANTIC),
        (1, u2, ExtractionStrategyType.LLM_SEMANTIC),
        (2, u3, ExtractionStrategyType.LLM_SEMANTIC),
        (3, u4, ExtractionStrategyType.TABLE_AWARE),
    ]
    chunks = _coalesce_units_by_section(items, max_chars=2000)
    assert len(chunks) == 3  # u1+u2 coalesced; u3 separate section; u4 table_row separate
    assert "Rule one" in chunks[0][1].content_text
    assert "Rule two" in chunks[0][1].content_text
    prov = chunks[0][1].metadata["coalesced_units"]
    assert [p["unit_id"] for p in prov] == ["u1", "u2"]
    assert chunks[1][1].section_path == ["Invoices"]
    assert chunks[2][1].block_type == "table_row"


def test_conflict_bucketing_separates_unrelated_domains():
    c_refund = _make_claim("c1", "u1", "Refunds must be requested within 30 days.", "Refunds", "requested within 30 days", "refunds", ExtractionStrategyType.DOMAIN_RULES)
    c_password = _make_claim("c2", "u2", "Passwords must rotate every 90 days.", "Passwords", "rotate every 90 days", "security", ExtractionStrategyType.DOMAIN_RULES)
    assert UnifiedExtractionPipeline._conflict_bucket_key(c_refund) != UnifiedExtractionPipeline._conflict_bucket_key(c_password)


@pytest.mark.asyncio
async def test_bounded_concurrency_preserves_order_and_isolates_unit_failures():
    class _StubRouter:
        async def extract(self, unit: ParsedEvidenceUnit, strategy: ExtractionStrategyType):
            await asyncio.sleep(0.02 if unit.unit_id == "u1" else 0.005)
            if unit.unit_id == "u2":
                raise ValueError("Malformed unit payload")
            return [_make_claim(f"c_{unit.unit_id}", unit.unit_id, unit.content_text, "Policy", unit.content_text, "policy", strategy)]

    pipeline = Layer5ExtractionPipeline(
        strategy_router=_StubRouter(),
        enable_concurrency=True,
        enable_coalescing=False,
        concurrency_override=2,
    )
    units = [
        _make_unit("u1", "Customer must pay all applicable taxes promptly within 30 days.", block_type="clause", start=0),
        _make_unit("u2", "Broken unit must fail safely without aborting the document.", block_type="clause", start=63),
        _make_unit("u3", "Microsoft may verify customer compliance once every calendar year.", block_type="clause", start=123),
    ]
    env = CanonicalSourceEnvelope(
        envelope_id=TEST_ENVELOPE_ID,
        asset_id=TEST_ASSET_ID,
        organization_id=uuid.UUID("e7a10000-0000-4000-8000-000000000010"),
        source_id=uuid.uuid4(),
        source_family="document",
        native_format="pdf",
        source_version="1.0",
        filename="test.pdf",
        raw_payload=b"Customer must pay all applicable taxes promptly within 30 days.\nBroken unit must fail safely without aborting the document.\nMicrosoft may verify customer compliance once every calendar year.",
        source_intent=SourceIntent.GOVERNANCE_POLICY,
        content_hash="abc",
    )
    ev_res = ParsedEvidenceResult(
        envelope_id=TEST_ENVELOPE_ID,
        asset_id=TEST_ASSET_ID,
        source_family="document",
        parser_name="test_parser",
        source_format="pdf",
        total_units=3,
        units=units,
    )
    res = await pipeline.process_envelope(env, ev_res)
    assert [c.candidate_id for c in res.candidates] == ["c_u1", "c_u3"]
    assert res.ledger_summary["concurrency_used"] == 2
