"""
Layer 5: Candidate Discovery Engine ("What might be a claim?").
Scans ParsedEvidenceUnits from Layer 4 and determines eligibility for claim extraction.
Identifies normative assertions, database invariants, schema constraints, table policies, and metric rules.
"""

from __future__ import annotations

import re
from typing import List, Tuple

from app.extraction.models import ExtractionStrategyType
from app.ingestion.parsers.evidence_model import ContentRole, ParsedEvidenceUnit


class CandidateDiscoveryEngine:
    """Discovers claim candidates from Layer 4 parsed evidence units."""

    # Modal verbs and normative policy markers
    MODAL_PATTERN = re.compile(
        r"\b(must|shall|required|requires|mandates?|prohibited|forbidden|should|enforces?|ensures?|responsib(?:le|ility)|authoriz(?:es?|ed)?|restricted to|always|never|guarantees?|holds the right|reserves the right|permitted|may|will not be granted|not be granted|will not grant|will be made|cannot|automatically\s+grants?|automatically\s+granted|agrees?\s+to\s+receive|agree\s+that|remain\s+valid|remains\s+valid|issue\s+a\s+refund|we[’']ll\s+issue|will\s+issue|limited\s+to|must\s+be\s+started|return\s+almost\s+any\s+physical\s+product|return\s+the\s+product\s+in\s+like-new\s+condition|limit\s+\d+\s+product\s+returns)\b",
        re.IGNORECASE,
    )
    # Thresholds, numerical values, and standard time windows
    THRESHOLD_PATTERN = re.compile(
        r"\b(\d+\s*(?:days?|hours?|minutes?|seconds?|months?|years?|percent|%|bits?|bytes?|ms))\b|\b(AES-?\d+|FIDO2|WebAuthn|MFA|TLS\s*v?\d*\.?\d*|SHA-?\d+)\b",
        re.IGNORECASE,
    )
    # Conversational decision keywords
    DECISION_PATTERN = re.compile(
        r"\b(approv(?:ed|ing|e)|agree|co-sign(?:ed)?|grant(?:ed)?|exempt(?:ion)?|decision|reject(?:ed)?|denied|deployed)\b",
        re.IGNORECASE,
    )
    # Payroll deductions and financial adjustments
    DEDUCTION_RECOVERY_PATTERN = re.compile(
        r"\b(deducted|deductions?|recovered|recovery|adjusted|reconciliation|clawback|holds the right to recover)\b",
        re.IGNORECASE,
    )
    # Company benefit or expense coverage
    BENEFIT_OR_EXPENSE_PATTERN = re.compile(
        r"\b(covered by|shipping costs?|reimburse|reimbursed|allowance)\b",
        re.IGNORECASE,
    )

    @classmethod
    def _is_policy_relevant_descriptive_prose(cls, text: str) -> bool:
        """Detect privacy, data-use, retention, consent, sharing, and rights prose worth LLM semantic inspection."""
        if not text or len(text.split()) < 12:
            return False
        low = text.lower()
        # Skip translation-link / navigation lists
        if low.count("http") >= 3 or "for translations of this" in low and len(text.split()) < 45:
            return False
        return bool(
            re.search(
                r"\b(?:personal\s+(?:data|information)|service\s+data|customer\s+data|privacy|disclos\w*|"
                r"retain\w*|retention|consent|user\s+rights|data\s+subject|security\s+measures|"
                r"shar(?:e|ing)|delet(?:e|ion)|process(?:ing|es)?|collect(?:s|ing|ion)?|subprocessor)\b",
                low,
            )
        )

    @staticmethod
    def _is_non_operative_boilerplate(text: str) -> str | None:
        """Fast pre-filter for navigation, dates/version history, CTA text, and short non-policy fragments."""
        s = (text or "").strip()
        if not s:
            return "Empty text unit."
        low = s.lower()
        words = s.split()
        # Navigation / breadcrumbs / accordions
        if (
            low.startswith(("back to ", "skip to main content", "expand all", "previous versions of "))
            or (low.count("http") >= 3 and len(words) < 55)
            or (low.count("(/terms/") >= 2 and len(words) < 80)
        ):
            return "Early triage: navigation, version-history links, or accordion boilerplate."
        # Standalone dates / metadata timestamps
        if len(words) <= 12 and re.match(
            r"^(?:last\s+(?:modified|updated)|effective\s+date|published\s+on|version\s+\d)\b",
            low,
        ):
            return "Early triage: standalone date or version metadata."
        # Pure CTA text
        if len(words) <= 12 and re.search(
            r"\b(?:contact\s+sales|start\s+free\s+trial|get\s+started|sign\s+in|learn\s+more|read\s+more)\b",
            low,
        ):
            return "Early triage: CTA button or link text."
        return None

    @classmethod
    def is_candidate(cls, unit: ParsedEvidenceUnit) -> Tuple[bool, ExtractionStrategyType, str]:
        """
        Evaluates an evidence unit.
        Returns (is_candidate, recommended_strategy, reason).
        """
        b_type = unit.block_type
        text = unit.content_text or ""
        s_data = unit.structured_data or {}

        # Early triage for non-structured prose/list units
        if b_type in ("paragraph", "clause", "list_item"):
            skip_reason = cls._is_non_operative_boilerplate(text)
            if skip_reason and not cls.MODAL_PATTERN.search(text) and not cls._is_policy_relevant_descriptive_prose(text):
                return False, ExtractionStrategyType.LLM_SEMANTIC, skip_reason
            from app.core.multilingual import is_multilingual_enabled as _is_ml_en
            has_cjk_zh = _is_ml_en("zh-CN") and any("\u4e00" <= ch <= "\u9fff" for ch in text)
            if len(text.strip()) < 30 and not has_cjk_zh and not cls.MODAL_PATTERN.search(text) and not cls.THRESHOLD_PATTERN.search(text):
                return False, ExtractionStrategyType.LLM_SEMANTIC, "Early triage: short non-policy fragment."

        # 1. Structured Database & BSON Records -> Deterministic Schema Extraction
        if b_type in ("database_record", "record_row", "structured_record"):
            # Has data fields or key-value entries
            if s_data.get("flattened_fields") or s_data.get("raw_record") or s_data.get("row_value"):
                return True, ExtractionStrategyType.DETERMINISTIC_SCHEMA, "Database record with typed field invariants."
            return True, ExtractionStrategyType.DETERMINISTIC_SCHEMA, "Structured operational record."

        # 2. Relational & Schema DDL Definitions -> Deterministic Schema Extraction
        if b_type in ("schema_definition", "column_definition"):
            return True, ExtractionStrategyType.DETERMINISTIC_SCHEMA, "Relational schema constraint / DDL definition."

        # 3. BI Metric Definitions & Lineage -> Deterministic Schema Extraction
        if b_type in ("metric_definition", "lineage_node", "config_property"):
            return True, ExtractionStrategyType.DETERMINISTIC_SCHEMA, "BI metric rule or lineage dependency."

        # 4. Structured Table Rows -> Table-Aware Extraction
        if b_type == "table_row":
            table_type = s_data.get("table_type")
            cols = s_data.get("columns") or getattr(unit, "cells", None) or {}
            col_keys_lower = [str(k).lower().strip() for k in cols.keys()]

            # Filter 4A: Revision History metadata (routed to document provenance)
            if table_type == "revision_history" or (
                any("ver" in k or "revision" in k for k in col_keys_lower)
                and any("date" in k or "description" in k for k in col_keys_lower)
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is document revision history metadata; routed to document provenance."

            # Filter 4B: Table of Contents / Outline (routed to document structure)
            if table_type == "table_of_contents" or (
                any("section" in k for k in col_keys_lower)
                and any("title" in k or "topic" in k for k in col_keys_lower)
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is table of contents/section outline; routed to document structure."

            # Filter 4C: Approver / Sign-off log (routed to authority record)
            if table_type == "approver_signoff" or (
                any("role" in k or "sign" in k for k in col_keys_lower)
                and any("name" in k or "designation" in k for k in col_keys_lower)
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is document approver sign-off metadata; routed to document authority record."

            # Filter 4D: Website Sitemap Footer Links (routed to navigation/metadata)
            if (
                table_type == "website_sitemap_footer"
                or any(k in ("what's new", "about microsoft", "microsoft store", "developer & it", "education", "company", "small business", "explore copilot", "windows 11 apps", "explore microsoft products") for k in col_keys_lower)
                or (any("developer" in k for k in col_keys_lower) and any("company" in k or "education" in k for k in col_keys_lower))
                or (any("copilot" in k for k in col_keys_lower) and any("windows" in k or "surface" in k for k in col_keys_lower))
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is website sitemap navigation footer; filtered from normative policy claims."

            ctx_lower = " > ".join(str(c) for c in (unit.hierarchical_context or [])).lower()

            # Filter 4E: Transaction Logs / Claims Registers / Ledger Records (e.g. Table 23)
            if any(k in ("claim id", "transaction id", "order id", "invoice no", "employee id", "amount claimed (inr)", "amount approved (inr)", "paid on") for k in col_keys_lower) and any(k in ("claim id", "transaction id", "order id", "invoice no") for k in col_keys_lower):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is historical transaction/claims register."

            # Filter 4F: Financial Budgets & Accounting Ledgers (e.g. Table 21)
            if (any("cost head" in k or "budget" in k or "variance" in k for k in col_keys_lower) and any("actual" in k or "variance" in k or "fy20" in k for k in col_keys_lower)) or "budget" in ctx_lower:
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is financial accounting/budget statement."

            # Filter 4G: Worked Examples / Calculation Illustrations (e.g. Table 27)
            if any(term in ctx_lower for term in ("worked example", "sample calculation", "calculation illustration")) or any(k in ("calculation note", "billed by hospital") for k in col_keys_lower) or any("line item" in k and "calculation" in str(col_keys_lower) for k in col_keys_lower):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is illustrative calculation example."

            # Filter 4H: Contact Directories (e.g. Table 26)
            if (
                any(k in ("email", "phone", "hours (ist)", "hours") for k in col_keys_lower)
                or (getattr(unit, "content_role", None) == ContentRole.CONTACT_INFO and not any(k in ("severity", "trigger", "action", "recovery", "level") for k in col_keys_lower))
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is support contact directory."

            # Filter 4I: Regulatory / Statute Citations (e.g. Table 28)
            if any(k in ("regulation", "act", "reference no.", "jurisdiction") for k in col_keys_lower) and any(k in ("regulation", "act", "reference no.") for k in col_keys_lower):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is external regulatory citation reference."

            # Filter 4J: Lexical Definitions & Acronym Glossaries (e.g. Table 5 & Table 29)
            if (any(k in ("acronym", "meaning") for k in col_keys_lower) and len(col_keys_lower) >= 2) or (any(k in ("term", "definition") for k in col_keys_lower) and any(k in ("clause ref.", "clause ref", "definition") for k in col_keys_lower)) or any(term in ctx_lower for term in ("definitions", "glossary", "acronyms")) or getattr(unit, "content_role", None) == ContentRole.DEFINITION:
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is lexical definition or acronym; routed to terminology glossary."

            # Filter 4K: Document Control & Governance Metadata (e.g. Table 1)
            if (any(k in ("policy title", "document number", "classification", "policy owner", "approving body") for k in col_keys_lower) or "document control" in ctx_lower) and not any(k in ("statutory", "company", "co-pay", "per diem", "allowance", "mileage") for k in col_keys_lower):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is document control metadata."

            # Filter 4L: Claimant / Employee Declaration Form (e.g. Table 30)
            if (
                any("declaration" in str(ctx).lower() for ctx in (unit.hierarchical_context or []))
                or any(k in ("i confirm the information is true and complete", "i have attached all original bills", "signature and date", "employee name", "claim reference") for k in col_keys_lower)
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is employee declaration form; filtered from normative policy claims."

            # Filter 4M: Table Section Header Rows (e.g. repeated 'Inpatient benefits' across all plan columns)
            non_empty_cells = [str(v).strip() for v in cols.values() if str(v).strip()]
            if non_empty_cells and len(cols) >= 3:
                if len(non_empty_cells) >= 2 and len(set(v.lower() for v in non_empty_cells)) == 1:
                    return False, ExtractionStrategyType.TABLE_AWARE, "Table row is section header pseudo-row; filtered from normative policy claims."
                if len(non_empty_cells) == 1 and len(cols) >= 3:
                    return False, ExtractionStrategyType.TABLE_AWARE, "Table row is section header span pseudo-row; filtered from normative policy claims."

            # Filter 4N: Navigation Grid / Category Directory Tables (e.g. DOC-061 Category Index)
            if (
                any("apps" in k.lower() for k in col_keys_lower)
                and any("analytics" in k.lower() for k in col_keys_lower)
                and any("threat protection" in k.lower() for k in col_keys_lower)
            ) or (
                len(col_keys_lower) >= 4
                and all(any(c in k for c in ("storage", "security", "auditing", "analytics", "broker", "management")) for k in col_keys_lower)
            ):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row is category navigation directory grid; filtered from normative policy claims."

            # Filter 4O: Orphan Column Index Tables (e.g. col0, col1, col2 or bullet-only headers)
            if cols and all(re.match(r"^(?:col\d+|●+|[\s•●❖\-_|*✓✔✗✘\.]+)$", str(k).strip()) or len(str(k).strip()) <= 2 for k in cols.keys()):
                return False, ExtractionStrategyType.TABLE_AWARE, "Table row lacks semantic column headers; filtered from normative policy claims."

            # Filter 4P: Empty-only, date-only, or website CTA/version-history rows
            from app.core.config import settings as _cfg_tbl
            if getattr(_cfg_tbl, "enable_extraction_taxonomy_v2", False):
                if not non_empty_cells:
                    return False, ExtractionStrategyType.TABLE_AWARE, "Table row contains only empty cells."
                date_only_re = re.compile(
                    r"^(?:last\s+modified\s+)?(?:\d{1,2}\s+)?(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{2,4}(?:\s+\d{1,4})?$|^\d{4}[-/]\d{1,2}[-/]\d{1,2}$",
                    re.IGNORECASE,
                )
                if all(date_only_re.match(v) or len(v) <= 4 for v in non_empty_cells):
                    return False, ExtractionStrategyType.TABLE_AWARE, "Table row contains only dates or version timestamps."
                if any(k in ("start free trial", "contact sales", "previous versions") for k in col_keys_lower):
                    return False, ExtractionStrategyType.TABLE_AWARE, "Table row is website CTA or version-history navigation."
                if any(re.match(r"^col\d+$", k) for k in col_keys_lower):
                    return False, ExtractionStrategyType.TABLE_AWARE, "Table row contains unresolved colN headers."

            # Eligible: Policy Matrix (e.g. Grade Notice Duration Matrix)
            if s_data.get("is_ambiguous"):
                return True, ExtractionStrategyType.TABLE_AWARE, "Table row policy matrix with ambiguous/merged cell layout requiring review."
            if cols:
                return True, ExtractionStrategyType.TABLE_AWARE, "Structured policy matrix row with defined columns."
            return True, ExtractionStrategyType.TABLE_AWARE, "Table row policy specification."

        # 5. Conversational Decisions & Messages
        if b_type == "chat_message":
            if cls.DECISION_PATTERN.search(text) or cls.MODAL_PATTERN.search(text):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Conversational decision or policy exemption."
            return False, ExtractionStrategyType.DOMAIN_RULES, "Informal chat message without decision."

        # Chinese Deontic Modal Check (DOC-068) - Gated by feature flag
        from app.core.multilingual import is_multilingual_enabled
        if is_multilingual_enabled("zh-CN"):
            if any("\u4e00" <= ch <= "\u9fff" for ch in text) and any(m in text for m in ("\u4e0d\u5f97", "\u5e94\u5f53", "\u5fc5\u987b", "\u5e94", "\u6709\u6743", "\u53ef\u4ee5")):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Chinese contract deontic policy assertion."

        # 6. Document Clauses, Paragraphs, List Items, Definitions, and Image OCR Units
        if b_type in ("clause", "paragraph", "list_item", "bullet", "definition", "image_ocr") or unit.structure_type in ("list_item", "definition", "image_ocr"):
            from app.extraction.deontic_classifier import DeonticClassifier

            # Operational Definition (e.g. Business Day, operational calendar, timeline basis)
            if b_type == "definition" or unit.structure_type == "definition":
                if ":" in text:
                    term_part, def_part = text.split(":", 1)
                    if term_part.strip() and any(w in text.lower() for w in ("day", "calendar", "holiday", "hour", "business", "timeline", "timeframe", "cutoff", "window", "period")):
                        return True, ExtractionStrategyType.DOMAIN_RULES, "Operational policy definition / calendar specification."

            # Filter out FAQ questions, introductory context, and document metadata upfront
            unit_role = getattr(unit, "content_role", None)
            if unit_role in (ContentRole.FAQ_QUESTION, ContentRole.INTRODUCTORY_CONTEXT, ContentRole.DOCUMENT_METADATA) or text.strip().endswith("?"):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Inquiry question, introductory context, or document metadata; non-canonical context."

            # Inherit parent context for list items / bullets
            parent_ctx = getattr(unit, "parent_context", None) or ""
            eval_text = f"{parent_ctx} {text}".strip() if parent_ctx else text

            # Filter out sample case studies, narrative customer anecdotes, and revision history
            h_path_str = " > ".join(getattr(unit, "heading_path", []) or []).lower()
            if any(term in h_path_str for term in ("sample case", "case studies", "case study", "revision history", "changelog", "document history")):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Illustrative case study or revision history; non-normative context."
            if re.match(r"^Case\s+[A-Z]\s*[:\-–]", text):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Illustrative case study scenario; non-normative context."
            if re.match(r"^[A-Z][a-z]+\s+(?:ordered|bought|purchased|received|contacted|returned)\b", text):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Illustrative customer anecdote; non-normative context."

            # Filter out running page headers / footers and pagination artifacts
            if re.search(r"\bPage\s+\d+\s+of\s+\d+\b", text, re.IGNORECASE) and len(text.split()) < 20:
                return False, ExtractionStrategyType.DOMAIN_RULES, "Running header/footer pagination artifact."
            if re.search(r"\b(?:[A-Za-z0-9_\-\.]{3,30}\s+Page\s+\d+\s+of\s+\d+|Document\s+[A-Za-z0-9_\-]+)\b", text, re.IGNORECASE) and len(text.split()) < 25:
                return False, ExtractionStrategyType.DOMAIN_RULES, "Document code / pagination footer artifact."
            if re.match(r"^(?:Vendor Agreement|Agreement Template)\b", text.strip(), re.IGNORECASE) and len(text.split()) < 10:
                return False, ExtractionStrategyType.DOMAIN_RULES, "Running document header template artifact."
            if re.match(r"^(?:[A-Za-z]+\s+\d{4}\s+\d+\s+IMPORTANT[—\-–]READ CAREFULLY|IMPORTANT[—\-–]READ CAREFULLY)\b", text.strip(), re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Document notice banner / title slug."
            if re.search(r"##\s*Page\s+\d+\b|^#\s+[A-Za-z\s]+Agreement\s*$", text.strip(), re.IGNORECASE) and len(text.split()) < 15:
                return False, ExtractionStrategyType.DOMAIN_RULES, "Markdown document/page title heading marker."

            # Filter out raw markdown table separators and empty cell fragments
            if text.strip().startswith("|") and ("---" in text or len(text.strip().replace("|", "").strip()) < 3):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Markdown table syntax or empty cell fragment."

            # Filter out web portal navigation breadcrumbs and icon font glyphs
            if any(glyph in text for glyph in ("\ue70d", "\ue70e", "\ue700", "\ue710")):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Web portal UI icon glyph / navigation fragment."
            if re.search(r"\b(?:Purchases and downloads\s+Manage your billing|Help with purchases\s+Gift cards|Support\s+Microsoft 365\s+Office Products|Devices\s+Account & billing Resources)\b", text, re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Web support portal navigation breadcrumb menu."

            # Filter out contact directory hours, phone numbers, and call-center preparatory steps
            if re.search(r"\b(?:1-800-\d{3}-\d{4}|Mon-Fri\s+\d|Pacific Time|call center hours|Please have your order number)\b", text, re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Customer support directory / phone line information."
            if re.match(r"^Agents will email your RMA\b", text):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Internal operational customer service timeframe."

            # Filter out boilerplate legal severability and copyright notices
            norm_text = re.sub(r"\s+", " ", text).strip()
            if re.search(r"\b(?:distinct and severable and a declaration|may be reproduced, stored in a retrieval system|defines the duration of notice and payout options|Effective\s+April\s+1,\s+2021,\s+this\s+policy\s+outlines)\b", norm_text, re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Standard boilerplate severability/confidentiality notice."
            if re.match(r"^(?:Version\s+Date\s+Change|Revision\s+History)\b", norm_text, re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Document revision history or changelog table."
            if re.match(r"^(?:For example|For instance)\b", norm_text, re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Illustrative example introductory phrase; non-normative context."

            # Filter out contract clause selection cross-references and broken wrap fragments
            if re.match(r"^(?:Clause \d+|Annex [A-Z0-9]+)\s*:\s*(?:In accordance with [^,]+,\s*)?the parties (?:select|agree|are detailed)\b", text, re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Standard contractual cross-reference / forum election clause."
            if re.search(r"\bClauses \d+ to\s*$", text) or re.match(r"^\d+\s+for any data to which it\b", text):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Broken sentence fragment or wrapped clause citation."
            if re.search(r"\b(?:best efforts to|from time to time by\s*[a-z]?|by exercising its rights under this|in accordance with section \d+\.?)$", text.strip(), re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Dangling broken clause fragment."
            if re.match(r"^(?:Section \d+\.?|Clauses? \d+ to \d+\.?|Article \d+\.?)$", text.strip(), re.IGNORECASE):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Standalone section title fragment without operative rule text."

            has_obligations = (
                any(ob.search(eval_text) for ob in DeonticClassifier.OBLIGATION_PATTERNS)
                or bool(cls.MODAL_PATTERN.search(eval_text))
                or any(w in eval_text.lower() for w in ("not on the non-refundable list", "not in the exclusion list", "cannot be returned", "cannot be refunded", "non-refundable"))
            )

            if unit_role == ContentRole.REFERENCE_CITATION and not has_obligations:
                return False, ExtractionStrategyType.DOMAIN_RULES, "Reference citation or external pointer; non-normative context."

            if re.match(r"^(?:for more information,? see|see documentation|refer to documentation)\b", text, re.IGNORECASE) and not has_obligations:
                return False, ExtractionStrategyType.DOMAIN_RULES, "Reference citation or external pointer; non-normative context."

            # Filter out procedural UI instructions in how-to articles
            from app.extraction.extractors.domain_rule_extractor import DomainRuleExtractor
            if DomainRuleExtractor.is_procedural_ui_instruction(text):
                return False, ExtractionStrategyType.DOMAIN_RULES, "Procedural UI instruction or click in how-to guide; non-normative action."

            modality, _, is_decision_eligible = DeonticClassifier.classify_text(eval_text)

            # Apply ProseNormativeClassifier for prose units: filter out non-rule corporate PR, hedging, and capability prose
            from app.extraction.prose_normative_classifier import ProseNormativeClassifier
            prose_role = ProseNormativeClassifier.classify_unit(eval_text, default_role=ContentRole.POLICY_RULE)
            if prose_role == ContentRole.NON_RULE_CONTEXT and not has_obligations:
                return False, ExtractionStrategyType.LLM_SEMANTIC, "Prose unit classified as non-rule context (hedging, capability, promotional)."

            # Filter out purpose/goal statements and preamble outlines
            if re.search(r"\b(?:primary goal is|aims to|outlines the expected|purpose of this policy|is designed to|is intended to|serves as|provides guidance)\b", text, re.IGNORECASE):
                return False, ExtractionStrategyType.LLM_SEMANTIC, "Informational guidance or purpose statement; filtered from decision gate."

            # Filter out purely descriptive statements unless unit contains explicit obligation modals
            # or is policy-relevant privacy/data-use prose under taxonomy v2
            from app.core.config import settings as _cfg_desc
            if (not is_decision_eligible or modality == "DESCRIPTIVE") and not has_obligations:
                if getattr(_cfg_desc, "enable_extraction_taxonomy_v2", False) and cls._is_policy_relevant_descriptive_prose(text):
                    return True, ExtractionStrategyType.LLM_SEMANTIC, "Policy-relevant descriptive privacy/data-use prose routed to LLM semantic extraction."
                return False, ExtractionStrategyType.LLM_SEMANTIC, "Informational prose without normative constraints."

            # Allow macro summary statements for non-canonical derived summary extraction
            if DeonticClassifier.is_macro_summary(text):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Macro summary statement for non-canonical derived summary extraction."

            # Eligible: Compound financial/settlement deductions requiring decomposition (fallback for concise docs)
            if DeonticClassifier.split_compound_deductions(text):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Financial settlement and deduction rules requiring atomic decomposition."

            # Eligible: Dedicated deduction and recovery clauses (e.g. laptop retention, loans, tax deductions)
            if cls.DEDUCTION_RECOVERY_PATTERN.search(text) and len(text.split()) > 4:
                return True, ExtractionStrategyType.DOMAIN_RULES, "Payroll deduction or financial recovery policy clause."

            # Eligible: HR termination, severance, or notice policy clauses
            if re.search(r"\b(?:minimum of two weeks|written notice|resignation|final paycheck|position elimination|severance pay|pay instead of notice|pay in (?:lieu|place) of notice)\b", text, re.IGNORECASE):
                return True, ExtractionStrategyType.DOMAIN_RULES, "HR termination, notice, or severance policy clause."

            # Eligible: Policy Effective Date specification
            if re.search(r"\bEffective\s+([A-Za-z]+\s+\d{1,2},\s+\d{4}|\d{4}-\d{2}-\d{2})\b|\beffective\s+date\b", text, re.IGNORECASE):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Policy effective date specification."

            # Eligible: Company benefit or expense coverage (e.g. shipping costs covered)
            if cls.BENEFIT_OR_EXPENSE_PATTERN.search(text) and len(text.split()) > 4:
                return True, ExtractionStrategyType.DOMAIN_RULES, "Company expense or benefit policy clause."

            # Eligible: Product return exclusions and specifications
            if any(w in text.lower() for w in ("clearly personalized", "made to your specifications", "custom-made", "cannot be returned", "inseparably mixed", "unsealed after delivery")):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Product return exclusion or specification restriction."

            has_modal = bool(cls.MODAL_PATTERN.search(text))
            has_threshold = bool(cls.THRESHOLD_PATTERN.search(text))

            from app.core.config import settings as _cfg_cd
            use_v2_llm_routing = getattr(_cfg_cd, "enable_extraction_taxonomy_v2", False)
            target_prose_strategy = (
                ExtractionStrategyType.LLM_SEMANTIC
                if use_v2_llm_routing
                else ExtractionStrategyType.DOMAIN_RULES
            )

            if modality == "PROHIBITION":
                return True, target_prose_strategy, "Strict policy prohibition clause."
            elif has_modal and has_threshold:
                return True, target_prose_strategy, "Strict policy clause with modal obligations and numerical thresholds."
            elif has_modal or modality in ("OBLIGATION", "PERMISSION"):
                return True, target_prose_strategy, "Normative assertion containing modal requirements or discretionary permissions."
            elif has_threshold and len(text.split()) > 4:
                return True, ExtractionStrategyType.LLM_SEMANTIC, "Factual claim containing quantitative thresholds."
            elif use_v2_llm_routing and len(text.split()) >= 15 and any(
                kw in text.lower()
                for kw in ("data", "privacy", "personal", "customer", "google", "microsoft", "process", "processing", "security", "services", "notice", "addendum")
            ):
                return True, ExtractionStrategyType.LLM_SEMANTIC, "Substantive policy/privacy prose routed to LLM semantic extraction."
            return False, ExtractionStrategyType.LLM_SEMANTIC, "Informational prose without normative constraints."

        # 7. Headings (context providers, generally not standalone claims)
        if b_type == "heading":
            if any(w in text.lower() for w in ("must", "shall", "required", "prohibited", "shall not", "cannot")):
                return True, ExtractionStrategyType.DOMAIN_RULES, "Composite heading with actionable policy prose."
            return False, ExtractionStrategyType.DOMAIN_RULES, "Structural heading without standalone claim."

        return False, ExtractionStrategyType.DOMAIN_RULES, "Unrecognized block type."

    @classmethod
    def discover_candidates(
        cls, units: List[ParsedEvidenceUnit]
    ) -> List[Tuple[ParsedEvidenceUnit, ExtractionStrategyType, str]]:
        """Filters an evidence unit list to only candidate units with assigned extraction strategies."""
        candidates = []
        for u in units:
            eligible, strategy, reason = cls.is_candidate(u)
            if eligible:
                candidates.append((u, strategy, reason))
        return candidates
