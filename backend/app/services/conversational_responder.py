"""
Lightweight Conversational Responder (Pre-Retrieval Layer).

Handles greetings, thanks, goodbyes, identity, capability questions, and
simple acknowledgments before retrieval or policy synthesis. Never invokes
vector search, produces fake citations, or makes policy determinations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class ConversationalReply:
    intent_type: str  # greeting | thanks | goodbye | identity | capability | acknowledgment
    message: str
    suggested_follow_ups: List[str] = field(default_factory=list)


class ConversationalResponder:
    """Deterministic conversational handler executed before retrieval."""

    _GREETING_RE = re.compile(
        r"^(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|greetings|hi\s+there|hello\s+trulin|hey\s+trulin)[!.\s]*$",
        re.IGNORECASE,
    )
    _THANKS_RE = re.compile(
        r"^(?:thanks|thank\s+you|thank\s+you\s+so\s+much|thx|many\s+thanks|appreciate\s+it)[!.\s]*$",
        re.IGNORECASE,
    )
    _GOODBYE_RE = re.compile(
        r"^(?:bye|goodbye|see\s+you|see\s+ya|take\s+care|have\s+a\s+(?:good|great)\s+day)[!.\s]*$",
        re.IGNORECASE,
    )
    _IDENTITY_RE = re.compile(
        r"^(?:who\s+are\s+you|what\s+are\s+you|what\s+is\s+trulin|tell\s+me\s+about\s+yourself)[?!.\s]*$",
        re.IGNORECASE,
    )
    _CAPABILITY_RE = re.compile(
        r"^(?:what\s+can\s+you\s+do|how\s+do\s+you\s+work|how\s+can\s+you\s+help|what\s+can\s+i\s+ask|help|help\s+me)[?!.\s]*$",
        re.IGNORECASE,
    )
    _ACK_RE = re.compile(
        r"^(?:ok|okay|got\s+it|makes\s+sense|cool|sure|sounds\s+good|alright)[!.\s]*$",
        re.IGNORECASE,
    )

    DEFAULT_FOLLOW_UPS = [
        "Can Google use customer data to train generative AI models?",
        "Can I approve this refund?",
        "What security requirements apply to Google Cloud?",
    ]

    @classmethod
    def match(cls, raw_text: str) -> Optional[ConversationalReply]:
        """Return a ConversationalReply if the input is pure conversational small talk."""
        text = (raw_text or "").strip()
        if not text:
            return None

        if cls._GREETING_RE.match(text):
            return ConversationalReply(
                intent_type="greeting",
                message=(
                    "Hi! I'm Trulin, your policy and compliance copilot. "
                    "I can answer questions from your authorized documents, evaluate proposed actions, "
                    "and show the verified evidence behind every answer."
                ),
                suggested_follow_ups=list(cls.DEFAULT_FOLLOW_UPS),
            )

        if cls._THANKS_RE.match(text):
            return ConversationalReply(
                intent_type="thanks",
                message="You're welcome! Want me to check another policy or evaluate a proposed action?",
                suggested_follow_ups=[
                    "What are the data deletion timelines on Google Cloud?",
                    "What activities are prohibited under Google's Generative AI policy?",
                ],
            )

        if cls._GOODBYE_RE.match(text):
            return ConversationalReply(
                intent_type="goodbye",
                message="Goodbye! Whenever you need an evidence-backed policy check or action review, just ask.",
                suggested_follow_ups=[],
            )

        if cls._IDENTITY_RE.match(text):
            return ConversationalReply(
                intent_type="identity",
                message=(
                    "I'm Trulin, an evidence-grounded policy and compliance copilot for your organization's "
                    "authorized documents. Every substantive answer I give is backed by verified citations—"
                    "and if the documents don't support an answer, I'll tell you directly."
                ),
                suggested_follow_ups=list(cls.DEFAULT_FOLLOW_UPS),
            )

        if cls._CAPABILITY_RE.match(text):
            return ConversationalReply(
                intent_type="capability",
                message=(
                    "I can answer policy questions with inline citations, assess whether a proposed action "
                    "is allowed or blocked, surface required conditions and exceptions, and show the exact "
                    "source evidence behind every answer."
                ),
                suggested_follow_ups=list(cls.DEFAULT_FOLLOW_UPS),
            )

        if cls._ACK_RE.match(text):
            return ConversationalReply(
                intent_type="acknowledgment",
                message="Got it! What policy question or action would you like me to check next?",
                suggested_follow_ups=list(cls.DEFAULT_FOLLOW_UPS[:2]),
            )

        return None
