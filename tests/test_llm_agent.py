"""Tests for the Groq (OpenAI-compatible) post generator, with the API mocked."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from linkedin_agent.ai.llm_agent import LLMAgent
from linkedin_agent.config import settings
from linkedin_agent.drafting.generator import generate_post_draft
from linkedin_agent.models import Article


def _completion(text):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class TestLLMAgent:
    def test_generates_and_cleans_post(self):
        agent = LLMAgent("gsk_test")
        agent.client = MagicMock()
        agent.client.chat.completions.create.return_value = _completion(
            "Here's a LinkedIn post: This changed how I think about caching."
        )

        post = agent.generate_linkedin_post(
            title="Caching", url="https://example.com/a", summary="s", article_content="body"
        )

        kwargs = agent.client.chat.completions.create.call_args.kwargs
        assert kwargs["model"] == settings.ai_model
        assert kwargs["messages"][0]["role"] == "system"
        assert "body" in kwargs["messages"][1]["content"]
        assert post.startswith("This changed")
        assert "https://example.com/a" in post

    def test_cleans_ai_typography(self):
        agent = LLMAgent("gsk_test")
        text = "Caching is hard—really hard. It’s a “day‑to‑day” issue…\n\n#caching"
        post = agent._clean_response(text, "https://example.com/a")
        assert post == (
            "Caching is hard, really hard. It's a \"day-to-day\" issue...\n\n"
            "https://example.com/a\n\n#caching"
        )

    def test_api_failure_returns_none(self):
        agent = LLMAgent("gsk_test")
        agent.client = MagicMock()
        agent.client.chat.completions.create.side_effect = RuntimeError("rate limited")
        assert agent.generate_linkedin_post("t", "https://e.com", "s", article_content="b") is None

    def test_uses_groq_endpoint_by_default(self):
        assert "groq.com" in str(LLMAgent("gsk_test").client.base_url)


class TestGeneratorKeyHandling:
    article = Article(title="T", url="https://example.com/x", summary="One. Two.")

    def test_no_key_skips_ai(self):
        with patch("linkedin_agent.drafting.generator.LLMAgent") as agent_cls:
            post = generate_post_draft(self.article)
        agent_cls.assert_not_called()
        assert "https://example.com/x" in post

    def test_key_uses_ai(self):
        with patch("linkedin_agent.drafting.generator.LLMAgent") as agent_cls:
            agent_cls.return_value.generate_linkedin_post.return_value = (
                "A thoughtful post. https://example.com/x #tech"
            )
            post = generate_post_draft(self.article, api_key="gsk_test")
        agent_cls.assert_called_once_with("gsk_test")
        assert post == "A thoughtful post. https://example.com/x #tech"
