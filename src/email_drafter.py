"""Draft one cold email from the analysis notes.

Tone is a closed set so the UI and the prompt cannot drift apart. The
sign-off uses the configured sender name and does not invent a company.
A weak draft can be rewritten once. That rewrite is still a draft.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import anthropic

if TYPE_CHECKING:
    from src.draft_eval import DraftScore

from src.config import require_anthropic_api_key
from src.llm_client import create_message, message_text
from src.llm_json import parse_llm_json
from src.models import DEFAULT_MODEL, EmailDraft, NeedAnalysis, resolve_sender_name
from src.prompts import (
    EMAIL_REPAIR_PROMPT,
    EMAIL_SYSTEM_PROMPT,
    EMAIL_USER_PROMPT,
    PROMPT_VERSION,
    TONE_DESCRIPTIONS,
)

logger = logging.getLogger(__name__)

# Checks a second call can realistically fix. Length and invented digits are
# still scored when choosing which draft to keep. They do not, by themselves,
# spend another model call.
_REPAIRABLE = ("fact_citation", "banned_phrase", "personalization", "clear_ask")
_MAX_PAGE_CHARS = 8000


def _draft_from_prompt(
    client: anthropic.Anthropic,
    model: str,
    user_prompt: str,
    tone: str,
) -> EmailDraft:
    message = create_message(client, model, EMAIL_SYSTEM_PROMPT, user_prompt, max_tokens=1000)
    data = parse_llm_json(message_text(message))
    return EmailDraft(
        subject=data["subject"],
        body=data["body"],
        tone=tone,
        prompt_version=PROMPT_VERSION,
        model=model,
    )


def _page_for_review(analysis: NeedAnalysis, page_text: str) -> str:
    """Prefer the scraped page. Fall back to quotes the notes already copied."""
    text = page_text.strip()
    if text:
        return text[:_MAX_PAGE_CHARS]
    quotes = "\n".join(item.quote.strip() for item in analysis.evidence if item.quote.strip())
    return quotes[:_MAX_PAGE_CHARS]


def _review_draft(analysis: NeedAnalysis, draft: EmailDraft, page_text: str) -> DraftScore | None:
    """Score one draft. None when there is no page text to score against."""
    from src.draft_eval import score_review

    text = _page_for_review(analysis, page_text)
    if not text:
        return None
    return score_review(
        company=analysis.company_name,
        page_text=text,
        subject=draft.subject,
        body=draft.body,
        tone=draft.tone,
    )


def _passed_count(score: DraftScore) -> int:
    return sum(1 for check in score.checks if check.passed)


def draft_email(
    analysis: NeedAnalysis,
    api_key: str,
    sender_name: str | None = None,
    tone: str = "professional",
    model: str = DEFAULT_MODEL,
    page_text: str = "",
) -> EmailDraft:
    """Write one draft. An unknown tone falls back to professional rather than failing closed.

    When the page text is available and the draft misses a check a rewrite can
    fix, ask once more and keep the draft that passes more checks. The extra
    call still returns a draft. It does not send mail.
    """
    api_key = require_anthropic_api_key(api_key)
    sender_name = resolve_sender_name(sender_name)
    client = anthropic.Anthropic(api_key=api_key)
    tone_desc = TONE_DESCRIPTIONS.get(tone, TONE_DESCRIPTIONS["professional"])

    user_prompt = EMAIL_USER_PROMPT.format(
        analysis_json=analysis.model_dump_json(indent=2),
        tone=tone,
        tone_description=tone_desc,
        sender_name=sender_name,
    )

    logger.info("Generating email draft (tone: %s, prompt %s)...", tone, PROMPT_VERSION)
    draft = _draft_from_prompt(client, model, user_prompt, tone)
    score = _review_draft(analysis, draft, page_text)
    if score is None or not any(not score.passed(key) for key in _REPAIRABLE):
        logger.info('Email draft generated: "%s"', draft.subject)
        return draft

    misses = ", ".join(check.label for check in score.checks if not check.passed)
    logger.info("Draft missed %s. Asking once more.", misses)
    repair_prompt = EMAIL_REPAIR_PROMPT.format(
        misses=misses,
        tone=tone,
        tone_description=tone_desc,
        sender_name=sender_name,
        page_text=_page_for_review(analysis, page_text),
        subject=draft.subject,
        body=draft.body,
    )
    repaired = _draft_from_prompt(client, model, repair_prompt, tone)
    repaired_score = _review_draft(analysis, repaired, page_text)
    if repaired_score is not None and _passed_count(repaired_score) > _passed_count(score):
        draft = repaired
    logger.info('Email draft generated: "%s"', draft.subject)
    return draft
