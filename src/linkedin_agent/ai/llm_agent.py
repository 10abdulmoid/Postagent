"""LLM integration for post generation via an OpenAI-compatible API (Groq by default)."""

import logging
import re
from typing import Optional

from bs4 import BeautifulSoup
from openai import OpenAI, AuthenticationError

from ..config import settings
from ..utils.redact import redact
from ..utils.safe_fetch import FetchBlocked, FetchFailed, safe_get

logger = logging.getLogger(__name__)

MAX_ARTICLE_BYTES = 2 * 1024 * 1024


def fetch_article_content(url: str, max_chars: int = 4000) -> Optional[str]:
    """
    Fetch and extract the main text content from an article URL.

    Args:
        url: The article URL (user-supplied or from a feed, so fetched with safe_get)
        max_chars: Maximum characters to return (to avoid token limits)

    Returns:
        Extracted article text or None if fetch fails
    """
    try:
        result = safe_get(url, max_bytes=MAX_ARTICLE_BYTES)
        if result.status_code != 200:
            logger.warning(f"Failed to fetch article content from {url}: HTTP {result.status_code}")
            return None

        soup = BeautifulSoup(result.text, "html.parser")

        # Remove script, style, nav, footer, header elements
        for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript"]):
            tag.decompose()

        # Look for common article containers
        article_content = None
        for selector in ["article", "main", "[role='main']", ".post-content", ".article-content", ".entry-content", "#content", ".content"]:
            content = soup.select_one(selector)
            if content:
                article_content = content
                break

        # Fall back to body if no article container found
        if not article_content:
            article_content = soup.body if soup.body else soup

        # Extract text from paragraphs
        paragraphs = article_content.find_all("p")
        if paragraphs:
            text = "\n\n".join(p.get_text(strip=True) for p in paragraphs if p.get_text(strip=True))
        else:
            text = article_content.get_text(separator="\n", strip=True)

        # Clean up whitespace
        lines = [line.strip() for line in text.split("\n") if line.strip()]
        text = "\n".join(lines)

        if len(text) > max_chars:
            text = text[:max_chars] + "..."

        logger.info(f"Fetched {len(text)} chars from {url}")
        return text if text else None

    except (FetchBlocked, FetchFailed) as e:
        logger.warning(f"Failed to fetch article content from {url}: {e}")
        return None
    except Exception as e:
        logger.warning(f"Failed to parse article content from {url}: {type(e).__name__}")
        return None


class LLMAgent:
    """Generates LinkedIn posts with the user's own API key."""

    def __init__(self, api_key: str):
        self.client = OpenAI(api_key=api_key, base_url=settings.ai_base_url, timeout=60)
        self.model = settings.ai_model
        # Why the last generate_linkedin_post call returned None, for showing the user.
        self.last_error: Optional[str] = None

    def validate_key(self) -> tuple[bool, str]:
        """Check the key works before saving it. Returns (ok, error_message)."""
        try:
            self.client.models.list()
            return True, ""
        except AuthenticationError:
            return False, "The API key was rejected. Check that you copied the whole key."
        except Exception as e:
            logger.warning(f"Could not validate API key: {e}")
            return False, "Could not reach the AI provider to check the key. Try again."

    def generate_linkedin_post(
        self,
        title: str,
        url: str,
        summary: str,
        article_content: Optional[str] = None,
    ) -> Optional[str]:
        """
        Generate an engaging LinkedIn post.

        Returns:
            Generated post text or None if generation fails
        """
        self.last_error = None
        if not article_content:
            logger.info(f"No content provided, fetching from URL: {url}")
            article_content = fetch_article_content(url)

        try:
            prompt = self._build_prompt(title, url, summary, article_content)

            logger.info(f"Generating AI post for: {title}")
            extra = {}
            if "gpt-oss" in self.model:
                # Reasoning model: its thinking counts toward max_tokens, so keep it short.
                extra["reasoning_effort"] = "low"
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": self._get_system_prompt()},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.7,
                max_tokens=2000,
                **extra,
            )

            post_text = (response.choices[0].message.content or "").strip()
            if not post_text:
                self.last_error = "The AI returned an empty reply."
                return None

            post_text = self._clean_response(post_text, url)

            logger.info(f"AI generated post ({len(post_text)} chars)")
            return post_text

        except AuthenticationError:
            logger.error("AI generation failed: API key rejected")
            self.last_error = "Your API key was rejected. Save a new one in Settings."
            return None
        except Exception as e:
            logger.error(f"AI generation failed: {redact(str(e))}")
            self.last_error = f"The AI request failed: {redact(str(e))[:200]}"
            return None

    def _get_system_prompt(self) -> str:
        """Get the system prompt for LinkedIn post generation."""
        return """You write short LinkedIn posts for a software professional who is sharing an article they read. The post goes out under their name, so it has to read like they typed it themselves in a few minutes, not like a content writer or an AI produced it.

VOICE
- Plain, everyday words. Write the way a developer talks to colleagues at work.
- Short sentences. Mix in a longer one now and then, but never pile up clauses.
- One clear point per post. Say what the article is about and why it is worth reading.
- A little opinion is good ("I think", "I'm not sure about", "this part was useful"). Keep it low-key.

STORYTELLING
- No dramatic or poetic framing. No metaphors like "the heartbeat of coding", "a north star", "the elephant in the room", "a double-edged sword".
- No scene-setting openings ("Picture this", "Imagine a world", "Let that sink in").
- At most one short sentence of personal context, and only if it is generic and safe. Never invent a specific experience, project, team, employer, number or event. You know nothing about the author's life.

PUNCTUATION
- Only periods, commas and the occasional question mark.
- No em dashes or en dashes. No semicolons. No exclamation marks. No ellipses.
- No emojis, no arrows, no bullet points, no bold text, no headings.
- Use straight quotes and plain hyphens only.

WORDS AND PHRASES TO NEVER USE
delve, dive into, deep dive, unlock, unleash, harness, leverage, game-changer, landscape, realm, tapestry, journey, navigate, elevate, empower, foster, robust, seamless, cutting-edge, transformative, pivotal, crucial, paramount, ever-evolving, in today's fast-paced world, it's worth noting, here's the thing, let's be honest, the real question is, not just X but Y, thrilled, excited to share, buckle up, hot take, food for thought.

STRUCTURE
- 3 to 6 short paragraphs of one to three sentences each, 80 to 180 words in total.
- Open with a direct statement about the topic. Do not open with a question or with "I just read".
- Do not end with a summary line or a motivational line.
- You may end with one simple, specific question, but only if it is natural. Not every post needs one.
- Put the article link on its own line near the end.
- Then 2 or 3 specific hashtags that match the topic. Never generic ones like #tech, #innovation or #technology.

HONESTY
- You are the reader, not the author. Describe what the article's authors did or found in the third person ("the team moved...", "the author argues..."). Never write "we" or "our" as if the author's work were yours.
- Only state what the article content says. If you only have the title, say what the article covers and why the topic matters, without claiming specific findings from it.

Output only the post text. No preamble, no title, no quotes around it."""

    def _build_prompt(self, title: str, url: str, summary: str, article_content: Optional[str] = None) -> str:
        """Build the user prompt for post generation."""
        if article_content:
            content_section = f"Article content:\n{article_content}"
        else:
            content_section = (
                "The article text could not be fetched. You only have the title and summary, "
                "so do not claim anything specific about what the article says."
            )

        return f"""Write the LinkedIn post for this article.

Title: {title}
Summary: {summary if summary else "None"}
Link: {url}

{content_section}

The article was written by someone else. Any "we", "our" or "I" in the title or text refers to its author, never to the person posting. Write about it in the third person."""

    # Typography that gives AI text away, mapped to what people type on a keyboard.
    _PUNCTUATION_FIXES = {
        "\u2014": ", ",  # em dash
        "\u2013": "-",  # en dash
        "\u2011": "-",  # non-breaking hyphen
        "\u2010": "-",  # hyphen
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2026": "...",
        "\u00a0": " ",
        "\u202f": " ",
    }

    def _clean_response(self, text: str, url: str) -> str:
        """Strip preambles and AI-looking typography, and make sure the link is there."""
        prefixes_to_remove = [
            "Here's a LinkedIn post",
            "Here is a LinkedIn post",
            "Sure, here's",
            "Sure! Here's",
            "Here's an engaging",
        ]
        for prefix in prefixes_to_remove:
            if text.lower().startswith(prefix.lower()):
                text = text[len(prefix):].lstrip(":").strip()

        for fancy, plain in self._PUNCTUATION_FIXES.items():
            text = text.replace(fancy, plain)
        text = re.sub(r" ,", ",", text)
        text = re.sub(r",\s*([.,?])", r"\1", text)  # ", ." left behind by a replaced dash
        text = re.sub(r"[ \t]{2,}", " ", text)
        text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)  # markdown bold
        text = "\n".join(line.rstrip() for line in text.splitlines())
        text = text.strip().strip('"').strip()

        if url not in text:
            # Put the link before a trailing hashtag line, if there is one.
            parts = text.rsplit("\n#", 1)
            if len(parts) == 2:
                text = f"{parts[0].rstrip()}\n\n{url}\n\n#{parts[1]}"
            else:
                text += f"\n\n{url}"

        return text
