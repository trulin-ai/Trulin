import json
import logging
from typing import Sequence

from openai import AsyncOpenAI
from pydantic import BaseModel

from app.core.config import settings
from app.llm.base import BaseLLMProvider
from app.llm.schemas import (
    ClaimExtractionResult,
    ContradictionResult,
    ExtractedClaim,
)

logger = logging.getLogger(__name__)

PROVIDER_TELEMETRY: dict[str, int] = {
    "calls": 0,
    "provider_402": 0,
    "timeout": 0,
    "rate_limit": 0,
    "truncated": 0,
    "fallback": 0,
}


def get_provider_telemetry() -> dict[str, int]:
    return dict(PROVIDER_TELEMETRY)


def reset_provider_telemetry() -> None:
    for k in PROVIDER_TELEMETRY:
        PROVIDER_TELEMETRY[k] = 0


def _record_provider_error(exc: Exception) -> None:
    msg = str(exc).lower()
    if "402" in msg or "in_flight_budget" in msg or "credits" in msg:
        PROVIDER_TELEMETRY["provider_402"] += 1
    elif "429" in msg or "rate" in msg:
        PROVIDER_TELEMETRY["rate_limit"] += 1
    elif "timeout" in msg or "timed out" in msg:
        PROVIDER_TELEMETRY["timeout"] += 1
    PROVIDER_TELEMETRY["fallback"] += 1


class LLMClaimExtractionOutput(BaseModel):
    claims: list[ExtractedClaim]


class LLMContradictionOutput(BaseModel):
    is_contradiction: bool
    conflict_type: str
    severity: str
    confidence: float
    reasoning: str


class OpenAIProvider(BaseLLMProvider):
    """OpenAI API & OpenAI-Compatible Gateway Provider (OpenRouter, Ox Alpha, Groq, etc.)."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "gpt-4o-mini",
        embedding_model: str = "text-embedding-3-small",
        default_headers: dict[str, str] | None = None,
    ):
        self.api_key = api_key or settings.openai_api_key or settings.openrouter_api_key or "sk-dummy"
        self.base_url = base_url or settings.openai_base_url
        self.model = model or settings.openai_model
        self.embedding_model = embedding_model or settings.openai_embedding_model
        
        client_kwargs: dict = {"api_key": self.api_key}
        if self.base_url:
            client_kwargs["base_url"] = self.base_url
        if default_headers:
            client_kwargs["default_headers"] = default_headers

        self.client = AsyncOpenAI(**client_kwargs)

    async def extract_claims(
        self,
        document_title: str,
        section_title: str,
        section_content: str,
    ) -> ClaimExtractionResult:
        system_prompt = (
            "You are an enterprise knowledge provenance and atomic claim extraction specialist.\n\n"
            "CRITICAL EXTRACTION DIRECTIVES:\n"
            "1. ATOMIC DECOMPOSITION: Split compound sentences into discrete, independent atomic facts. Never lump multiple distinct rules or conditions into one claim.\n"
            "2. ENTITY ANCHORING: Resolve all dangling pronouns ('they', 'it', 'the user', 'employees') using the Document Title and Section Header to ensure the Subject is fully qualified.\n"
            "3. STRUCTURED TRIPLET: Output Subject (entity/policy scope), Predicate (action/relation), Object (bound/value/target).\n"
            "4. MODALITY & TYPE: Set modality to 'MUST' (obligation), 'CAN' (permission), 'CANNOT' (prohibition), or 'IS' (definition). Set claim_type to 'policy', 'technical', 'financial', 'metric', or 'compliance'.\n"
            "5. NUMERIC EXTRACTION: If the claim contains a numerical threshold, duration, or percentage, set numeric_value (e.g. 14.0, 99.9) and numeric_unit ('days', 'percent', 'USD', etc.). Every number must exist verbatim in the text.\n"
            "6. EXACT CITATION: 'evidence_text_span' MUST be an exact verbatim substring from the Content.\n"
            "7. PROPOSITIONAL RIGOR & NOISE FILTER: Extract ONLY substantive, operative claims (rules, requirements, conditions, entitlements, liabilities). NEVER extract Table of Contents entries, page references, section headers, or metadata boilerplate (e.g. 'Points to Remember 5 3.3.', 'Purpose 4 2.', 'Internal Wingify 1').\n"
            "8. TABLE EXTRACTION: If tabular matrix data is present (such as Grade levels vs notice durations), linearize each row into a distinct, complete declarative policy rule."
        )

        user_prompt = (
            f"Document Hierarchy: {document_title} > {section_title}\n\n"
            f"Content to Extract From:\n{section_content}"
        )

        # 1. Attempt OpenAI structured output parsing
        try:
            response = await self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=LLMClaimExtractionOutput,
                temperature=0.0,
            )
            parsed = response.choices[0].message.parsed
            claims = parsed.claims if parsed else []
            return ClaimExtractionResult(
                claims=claims,
                extraction_model=self.model,
                extraction_method="openai_structured_outputs",
            )
        except Exception as parse_err:
            logger.debug("Structured parse unsupported or failed (%s); trying standard JSON mode", parse_err)

        # 2. Fallback to standard chat completion with JSON mode (compatible with OpenRouter / Ox Alpha)
        try:
            json_system_prompt = (
                f"{system_prompt}\n\n"
                "Return ONLY a valid JSON object with key 'claims':\n"
                '{"claims": [{"claim_text": "...", "subject": "...", "predicate": "...", "object": "...", '
                '"claim_type": "policy|technical|financial|metric|compliance", "modality": "MUST|CAN|CANNOT|IS", '
                '"numeric_value": 14.0, "numeric_unit": "days", "scope": "...", "confidence": 0.95, '
                '"evidence_text_span": "exact verbatim substring"}]}'
            )
            from app.core.config import settings
            max_toks = int(getattr(settings, "llm_extraction_max_tokens", 2048))
            PROVIDER_TELEMETRY["calls"] += 1
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": json_system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={"type": "json_object"},
                temperature=0.0,
                max_tokens=max_toks,
            )
            finish_reason = getattr(response.choices[0], "finish_reason", None)
            if finish_reason == "length":
                PROVIDER_TELEMETRY["truncated"] += 1
                raise ValueError("TRUNCATED_EXTRACTION: response reached max_tokens limit")
            content = response.choices[0].message.content or "{}"
            data = json.loads(content)
            raw_claims = data.get("claims", [])
            claims = []
            for c in raw_claims:
                # Handle possible field variations from diverse LLMs
                if "exact_span" in c and "evidence_text_span" not in c:
                    c["evidence_text_span"] = c["exact_span"]
                claims.append(ExtractedClaim(**c))
            return ClaimExtractionResult(
                claims=claims,
                extraction_model=self.model,
                extraction_method="openai_json_mode",
            )
        except Exception as json_err:
            err_low = str(json_err).lower()
            if (
                "TRUNCATED_EXTRACTION" in str(json_err)
                or "402" in err_low
                or "in_flight_budget_exhausted" in err_low
                or "exceed your available credits" in err_low
                or "429" in err_low
                or "rate limit" in err_low
                or "timeout" in err_low
            ):
                _record_provider_error(json_err)
                raise
            _record_provider_error(json_err)
            logger.warning("JSON mode extraction failed (%s); falling back to rule extractor", json_err)
            from app.llm.mock_provider import MockLLMProvider
            return await MockLLMProvider().extract_claims(document_title, section_title, section_content)

    async def extract_claims_batch(
        self,
        document_title: str,
        chunks: list[dict[str, str]],
    ) -> dict[str, ClaimExtractionResult]:
        """
        Extract claims from 3-5 adjacent chunks in a single JSON-mode request.
        Strictly maps every claim back to its exact `chunk_id` and fails the batch on malformed JSON.
        """
        if not chunks:
            return {}
        valid_ids = {c["chunk_id"] for c in chunks}
        blocks = "\n\n".join(
            f"=== CHUNK_ID: {c['chunk_id']} | SECTION: {c.get('section_title', 'Clause')} ===\n{c['content']}"
            for c in chunks
        )
        system_prompt = (
            "You are an enterprise knowledge provenance and atomic claim extraction specialist.\n"
            "Extract atomic, operative policy/technical/financial/compliance claims from each labeled CHUNK_ID below.\n"
            "RULES:\n"
            "1. Every claim MUST include 'chunk_id' matching the exact CHUNK_ID from which it was extracted.\n"
            "2. 'evidence_text_span' MUST be a verbatim or closely matching substring from that exact chunk.\n"
            "3. Set modality to 'MUST', 'CAN', 'CANNOT', or 'IS'. Set claim_type to 'policy', 'technical', 'financial', 'metric', or 'compliance'.\n"
            "4. Skip navigation, headers, dates, and non-operative fluff.\n"
            "Return ONLY a valid JSON object:\n"
            '{"claims": [{"chunk_id": "...", "claim_text": "...", "subject": "...", "predicate": "...", "object": "...", '
            '"claim_type": "policy|technical|financial|metric|compliance", "modality": "MUST|CAN|CANNOT|IS", '
            '"numeric_value": null, "numeric_unit": null, "scope": null, "confidence": 0.95, '
            '"evidence_text_span": "exact verbatim substring"}]}'
        )
        user_prompt = f"Document: {document_title}\n\n{blocks}"
        from app.core.config import settings
        base_toks = int(getattr(settings, "llm_extraction_max_tokens", 2048))
        max_toks = min(8192, max(4096, base_toks, len(chunks) * 1500))
        PROVIDER_TELEMETRY["calls"] += 1
        response = await self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.0,
            max_tokens=max_toks,
        )
        usage = getattr(response, "usage", None)
        if usage is not None:
            PROVIDER_TELEMETRY["prompt_tokens"] = PROVIDER_TELEMETRY.get("prompt_tokens", 0) + int(getattr(usage, "prompt_tokens", 0) or 0)
            PROVIDER_TELEMETRY["completion_tokens"] = PROVIDER_TELEMETRY.get("completion_tokens", 0) + int(getattr(usage, "completion_tokens", 0) or 0)
        finish_reason = getattr(response.choices[0], "finish_reason", None)
        if finish_reason == "length":
            PROVIDER_TELEMETRY["truncated"] += 1
            raise ValueError("TRUNCATED_EXTRACTION: batch response reached max_tokens limit")
        content = response.choices[0].message.content or "{}"
        data = json.loads(content)
        raw_claims = data.get("claims")
        if not isinstance(raw_claims, list):
            raise ValueError("Malformed batch JSON: missing 'claims' list")

        grouped: dict[str, list[ExtractedClaim]] = {cid: [] for cid in valid_ids}
        for item in raw_claims:
            if not isinstance(item, dict):
                raise ValueError("Malformed batch JSON: claim entry is not an object")
            cid = str(item.get("chunk_id") or "").strip()
            if cid not in valid_ids:
                raise ValueError(f"Malformed batch JSON: invalid chunk_id {cid!r}")
            if "exact_span" in item and "evidence_text_span" not in item:
                item["evidence_text_span"] = item["exact_span"]
            item_clean = {k: v for k, v in item.items() if k != "chunk_id"}
            grouped[cid].append(ExtractedClaim(**item_clean))

        return {
            cid: ClaimExtractionResult(
                claims=clist,
                extraction_model=self.model,
                extraction_method="openai_json_batch",
            )
            for cid, clist in grouped.items()
        }

    async def get_embedding(self, text: str) -> list[float]:
        try:
            response = await self.client.embeddings.create(
                model=self.embedding_model,
                input=text,
            )
            return response.data[0].embedding
        except Exception as emb_err:
            logger.debug("Embedding endpoint unavailable (%s); using deterministic vector", emb_err)
            from app.llm.mock_provider import MockLLMProvider
            return await MockLLMProvider().get_embedding(text)

    async def get_embeddings(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            response = await self.client.embeddings.create(
                model=self.embedding_model,
                input=list(texts),
            )
            return [item.embedding for item in response.data]
        except Exception as emb_err:
            logger.debug("Embeddings batch endpoint unavailable (%s); using deterministic vectors", emb_err)
            from app.llm.mock_provider import MockLLMProvider
            return await MockLLMProvider().get_embeddings(texts)

    async def evaluate_contradiction(
        self,
        claim_a_text: str,
        claim_b_text: str,
    ) -> ContradictionResult:
        # Fast local evaluation for illustrative examples, metadata headers, and temporal updates
        from app.llm.mock_provider import MockLLMProvider
        mock_eval = await MockLLMProvider().evaluate_contradiction(claim_a_text, claim_b_text)
        if not mock_eval.is_contradiction or mock_eval.conflict_type in ("illustrative_example", "temporal_outdated"):
            return mock_eval

        system_prompt = (
            "You are a logic and contradiction analysis engine. "
            "Evaluate whether Claim A and Claim B contradict each other, state conflicting requirements, "
            "or represent numerical discrepancies on the same topic."
        )

        user_prompt = (
            f"Claim A: {claim_a_text}\n"
            f"Claim B: {claim_b_text}\n\n"
            "Analyze if they contradict or disagree."
        )

        # 1. Attempt OpenAI structured output parsing
        try:
            response = await self.client.beta.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=LLMContradictionOutput,
                temperature=0.0,
            )
            parsed = response.choices[0].message.parsed
            if parsed:
                return ContradictionResult(
                    is_contradiction=parsed.is_contradiction,
                    conflict_type=parsed.conflict_type,
                    severity=parsed.severity,
                    confidence=parsed.confidence,
                    reasoning=parsed.reasoning,
                )
        except Exception as parse_err:
            logger.debug("Contradiction structured parse failed (%s); trying standard JSON mode", parse_err)

        # 2. Fallback to standard chat completion with JSON mode
        try:
            json_system_prompt = (
                f"{system_prompt}\n\n"
                "Return ONLY a valid JSON object matching: "
                '{"is_contradiction": bool, "conflict_type": "direct_contradiction|numerical_discrepancy|temporal_outdated|compatible", '
                '"severity": "high|medium|low", "confidence": 0.90, "reasoning": "one sentence explanation"}'
            )
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": json_system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={"type": "json_object"},
                temperature=0.0,
                max_tokens=512,
            )
            content = response.choices[0].message.content or "{}"
            data = json.loads(content)
            return ContradictionResult(
                is_contradiction=bool(data.get("is_contradiction", False)),
                conflict_type=str(data.get("conflict_type", "compatible")),
                severity=str(data.get("severity", "low")),
                confidence=float(data.get("confidence", 0.85)),
                reasoning=str(data.get("reasoning", "Evaluated via JSON mode.")),
            )
        except Exception as json_err:
            logger.debug("JSON mode contradiction eval failed (%s); using rule evaluator", json_err)
            from app.llm.mock_provider import MockLLMProvider
            return await MockLLMProvider().evaluate_contradiction(claim_a_text, claim_b_text)

    async def generate_grounded_answer(
        self,
        query: str,
        citations: list[dict],
        has_conflicts: bool = False,
        warnings: list[str] | None = None,
        history: list[dict] | None = None,
    ) -> str:
        """Synthesize a natural language, factual answer using the model."""
        if not citations:
            return (
                f'No verified claims or policies matching "{query}" were found in the current organization knowledge base. '
                "Please ingest the relevant documentation or connect enterprise data sources."
            )

        # Sanitize and format verified citations
        sanitized_citations = []
        for idx, c in enumerate(citations[:10]):
            text = c.get('claim_text', '').strip()
            if text.startswith("{") or '"connectors":' in text or "synthetic" in text.lower():
                continue
            if len(text) > 300:
                text = text[:300].rsplit(" ", 1)[0] + "..."
            sanitized_citations.append(
                f"[Source {idx + 1}] {text} (Document: {c.get('source_title', 'Knowledge Base')} > {c.get('section', 'General')}, Trust Score: {int(float(c.get('trust_score', 0.8))*100)}%)"
            )

        citations_context = "\n".join(sanitized_citations) if sanitized_citations else "No specific text excerpts available."

        warning_context = ""
        if warnings:
            warning_context = "\n⚠️ Potential Policy Discrepancies / Conflicts:\n" + "\n".join(f"- {w}" for w in warnings)

        system_prompt = (
            "You are Context Trust Layer Copilot, an enterprise governance intelligence assistant. "
            "Formulate an attractive, crisp, and well-structured answer directly answering the user's inquiry based strictly on the verified context.\n"
            "Structure the response clearly using Markdown:\n"
            "- Start with a clear 1-sentence **Bottom Line / Direct Answer**.\n"
            "- Use clean bullet points (`- `) with **bold keywords** for specific rules, numbers, dollar thresholds, durations, windows, eligible roles, or exceptions.\n"
            "- Attach citation markers like [Source 1], [Source 2] to material assertions.\n"
            "- If there are specific policies, section references, or caveats, state them in a bullet point or a brief note.\n"
            "- If there is a contradiction or gap in the verified knowledge base, explicitly mention it.\n"
            "DO NOT invent facts or override limitations. DO NOT write a single dense wall-of-text paragraph. Keep it visually engaging, scannable, and professional."
        )

        user_prompt = (
            f"User Question: {query}\n\n"
            f"Verified Enterprise Claims:\n{citations_context}\n"
            f"{warning_context}\n\n"
            "Please provide a structured, attractive, and authoritative answer for the user."
        )

        messages = [{"role": "system", "content": system_prompt}]
        if history:
            for turn in history[-4:]:
                r = turn.get("role")
                c = turn.get("content", "")
                if r in ("user", "assistant") and c:
                    messages.append({"role": r, "content": c[:300]})
        messages.append({"role": "user", "content": user_prompt})

        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=0.2,
                max_tokens=500,
            )
            content = response.choices[0].message.content
            if content and len(content.strip()) > 10:
                return content.strip()
        except Exception as chat_err:
            logger.warning("LLM answer synthesis failed (%s); using template synthesis", chat_err)

        from app.llm.mock_provider import MockLLMProvider
        return await MockLLMProvider().generate_grounded_answer(query, citations, has_conflicts, warnings, history=history)

    async def generate_completion(
        self,
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int = 300,
        temperature: float = 0.0,
    ) -> str:
        """Generate text completion via OpenAI or OpenAI-compatible gateway (OpenRouter)."""
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        response = await self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return response.choices[0].message.content or ""

