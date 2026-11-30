"""Tests for the email drafting module."""

import json
from unittest.mock import MagicMock, patch

import pytest
from src.email_drafter import EMAIL_SYSTEM_PROMPT, TONE_DESCRIPTIONS, draft_email
from src.models import DEFAULT_MODEL, EmailDraft, NeedAnalysis, PageEvidence
from src.prompts import PROMPT_VERSION

VALID_DRAFT_JSON = json.dumps(
    {
        "subject": "Quick question about your QA process",
        "body": "Hi there,\n\nI noticed Acme's focus on precision manufacturing...\n\nBest,\nJane Smith",
    }
)


def _make_analysis() -> NeedAnalysis:
    return NeedAnalysis(
        company_name="Acme Corp",
        company_summary="Widgets for enterprise",
        industry="Manufacturing",
        services_offered=["Widget Design"],
        pain_points=["Manual QA"],
        ai_opportunities=["Automated inspection"],
        value_proposition="AI-powered QA",
        recommended_angle="Quality control",
    )


def _mock_claude_response(text: str):
    message = MagicMock()
    block = MagicMock()
    block.text = text
    message.content = [block]
    return message


class TestDraftEmail:
    @patch("src.email_drafter.anthropic.Anthropic")
    def test_valid_response(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.return_value = _mock_claude_response(VALID_DRAFT_JSON)
        mock_client_cls.return_value = client

        result = draft_email(_make_analysis(), api_key="test-key")

        assert isinstance(result, EmailDraft)
        assert "QA" in result.subject
        assert "Acme" in result.body
        assert result.prompt_version == PROMPT_VERSION
        assert result.model == DEFAULT_MODEL

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_markdown_wrapped_response(self, mock_client_cls):
        client = MagicMock()
        wrapped = f"```json\n{VALID_DRAFT_JSON}\n```"
        client.messages.create.return_value = _mock_claude_response(wrapped)
        mock_client_cls.return_value = client

        result = draft_email(_make_analysis(), api_key="test-key")
        assert result.subject  # parsed successfully

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_tone_passed_to_prompt(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.return_value = _mock_claude_response(VALID_DRAFT_JSON)
        mock_client_cls.return_value = client

        draft_email(_make_analysis(), api_key="test-key", tone="bold")

        call_kwargs = client.messages.create.call_args
        user_msg = call_kwargs.kwargs["messages"][0]["content"]
        assert "bold" in user_msg.lower()

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_sender_name_in_prompt(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.return_value = _mock_claude_response(VALID_DRAFT_JSON)
        mock_client_cls.return_value = client

        draft_email(_make_analysis(), api_key="test-key", sender_name="Jane Smith")

        call_kwargs = client.messages.create.call_args
        user_msg = call_kwargs.kwargs["messages"][0]["content"]
        assert "Jane Smith" in user_msg

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_sender_name_defaults_from_env(self, mock_client_cls, monkeypatch):
        monkeypatch.setenv("SENDER_NAME", "Casey Lee")
        client = MagicMock()
        client.messages.create.return_value = _mock_claude_response(VALID_DRAFT_JSON)
        mock_client_cls.return_value = client

        draft_email(_make_analysis(), api_key="test-key")

        user_msg = client.messages.create.call_args.kwargs["messages"][0]["content"]
        assert "Casey Lee" in user_msg

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_placeholder_key_fails_before_the_client(self, mock_client_cls):
        with pytest.raises(Exception, match="your-anthropic-api-key"):
            draft_email(_make_analysis(), api_key="your-anthropic-api-key")
        mock_client_cls.assert_not_called()

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_invalid_json_raises(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.return_value = _mock_claude_response("Not valid JSON")
        mock_client_cls.return_value = client

        with pytest.raises(ValueError, match="LLM did not return valid JSON"):
            draft_email(_make_analysis(), api_key="test-key")

    @patch("src.llm_client.time.sleep")
    @patch("src.email_drafter.anthropic.Anthropic")
    def test_retries_on_rate_limit(self, mock_client_cls, mock_sleep):
        import anthropic as anthropic_mod

        client = MagicMock()
        error_response = MagicMock()
        error_response.status_code = 429
        error_response.headers = {}

        client.messages.create.side_effect = [
            anthropic_mod.RateLimitError(
                message="rate limited",
                response=error_response,
                body=None,
            ),
            _mock_claude_response(VALID_DRAFT_JSON),
        ]
        mock_client_cls.return_value = client

        result = draft_email(_make_analysis(), api_key="test-key")
        assert result.subject
        assert client.messages.create.call_count == 2


_PAGE = "Acme builds precision manufacturing widgets for regional plants."
_GOOD_BODY = (
    "Hi,\n\nAcme builds precision manufacturing widgets for regional plants. "
    "That line is specific enough to start from, and I would want to hear which "
    "part of the work is still manual before suggesting any change at all. "
    "A short note is better than a template.\n\nWorth a 15-minute chat?\n\nAda Example"
)


def _draft_json(subject: str, body: str) -> str:
    return json.dumps({"subject": subject, "body": body})


class TestDraftRepair:
    @patch("src.email_drafter.anthropic.Anthropic")
    def test_a_draft_that_already_passes_is_not_rewritten(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.return_value = _mock_claude_response(
            _draft_json("Precision widgets", _GOOD_BODY)
        )
        mock_client_cls.return_value = client

        result = draft_email(_make_analysis(), api_key="test-key", page_text=_PAGE)

        assert "Acme" in result.body
        assert client.messages.create.call_count == 1

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_a_failed_draft_is_rewritten_once_and_not_sent(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.side_effect = [
            _mock_claude_response(
                _draft_json(
                    "Hello",
                    "I hope this email finds you well.\n\nWorth a 15-minute chat?\n\nAda",
                )
            ),
            _mock_claude_response(_draft_json("Precision widgets", _GOOD_BODY)),
        ]
        mock_client_cls.return_value = client

        result = draft_email(_make_analysis(), api_key="test-key", page_text=_PAGE)

        assert "precision manufacturing widgets" in result.body
        assert client.messages.create.call_count == 2
        assert (
            "failed these checks"
            in client.messages.create.call_args.kwargs["messages"][0]["content"]
        )

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_a_rewrite_that_does_not_improve_the_score_is_discarded(self, mock_client_cls):
        client = MagicMock()
        client.messages.create.side_effect = [
            _mock_claude_response(
                _draft_json("Keep me", "Hello there.\n\nWorth a 15-minute chat?\n\nAda")
            ),
            _mock_claude_response(
                _draft_json("Replace me", "Hello again.\n\nWorth a 15-minute chat?\n\nAda")
            ),
        ]
        mock_client_cls.return_value = client

        result = draft_email(_make_analysis(), api_key="test-key", page_text=_PAGE)

        assert result.subject == "Keep me"
        assert client.messages.create.call_count == 2

    @patch("src.email_drafter.anthropic.Anthropic")
    def test_quotes_in_the_notes_are_enough_to_score_a_rewrite(self, mock_client_cls):
        analysis = _make_analysis()
        analysis.evidence.append(
            PageEvidence(
                claim="They build widgets.",
                quote="precision manufacturing widgets for regional plants",
            )
        )
        client = MagicMock()
        client.messages.create.side_effect = [
            _mock_claude_response(
                _draft_json("Hello", "Generic note.\n\nWorth a 15-minute chat?\n\nAda")
            ),
            _mock_claude_response(_draft_json("Precision widgets", _GOOD_BODY)),
        ]
        mock_client_cls.return_value = client

        result = draft_email(analysis, api_key="test-key")

        assert "Acme" in result.body
        repair = client.messages.create.call_args_list[1].kwargs["messages"][0]["content"]
        assert "precision manufacturing widgets for regional plants" in repair


class TestToneDescriptions:
    def test_all_tones_exist(self):
        for tone in ["professional", "conversational", "bold", "consultative"]:
            assert tone in TONE_DESCRIPTIONS
            assert len(TONE_DESCRIPTIONS[tone]) > 10

    def test_system_prompt_sets_email_constraints(self):
        lowered = EMAIL_SYSTEM_PROMPT.lower()
        assert "200 words" in EMAIL_SYSTEM_PROMPT or "concise" in lowered
        assert "sender" in lowered
        assert "different company" in lowered
