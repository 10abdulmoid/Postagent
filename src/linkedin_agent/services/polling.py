"""Turning articles into drafts for one user, from a pasted link or their feeds."""

import logging
import time
from typing import Optional

from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..crypto import decrypt
from ..db import Database
from ..drafting.generator import draft_post
from ..feeds.normalize import normalize_url
from ..feeds.rss import fetch_feed
from ..images.unsplash import generate_image_search_query, search_image
from ..models import Article, Draft, User

logger = logging.getLogger(__name__)


def user_api_key(user: User) -> Optional[str]:
    """The user's decrypted AI key, or None if unset or unreadable."""
    if not user.groq_key_encrypted:
        return None
    key = decrypt(user.groq_key_encrypted)
    if key is None:
        logger.warning(f"Could not decrypt AI key for user {user.id}; was SECRET_KEY changed?")
    return key


async def create_draft_for_article(
    db: Database, user: User, article: Article, include_image: bool = False
) -> tuple[int, Optional[str]]:
    """
    Generate a post for the article and save it as one of the user's drafts.

    Returns:
        (draft id, note) where note says why the basic template was used instead of AI,
        or None when the AI wrote the post.
    """
    api_key = user_api_key(user)
    # Generation makes blocking network calls; keep them off the event loop.
    post_text, ai_problem = await run_in_threadpool(draft_post, article, api_key)
    if not api_key:
        ai_problem = (
            "Your saved API key can't be read (the server's SECRET_KEY changed). Save it again in Settings."
            if user.groq_key_encrypted
            else "No API key saved. Add your Groq key in Settings for AI-written posts."
        )

    image_url = image_thumb_url = image_attribution = None
    if include_image and settings.unsplash_access_key:
        image = await search_image(generate_image_search_query(article.title, article.summary))
        if image:
            image_url = image.url
            image_thumb_url = image.thumb_url
            image_attribution = image.get_attribution()

    draft = Draft(
        id=None,
        title=article.title,
        url=article.url,
        summary=article.summary,
        post_text=post_text,
        status="PENDING",
        created_at=int(time.time()),
        image_url=image_url,
        image_thumb_url=image_thumb_url,
        image_attribution=image_attribution,
    )
    draft_id = db.create_draft(user.id, draft)
    db.prune_drafts(user.id, keep=settings.max_kept_drafts_per_user)
    return draft_id, ai_problem


def pending_room(db: Database, user: User) -> int:
    """How many more pending drafts the user may have."""
    return max(0, settings.max_pending_drafts_per_user - db.count_drafts(user.id)["PENDING"])


async def poll_for_user(
    db: Database, user: User, max_drafts: int = 10, include_images: bool = False
) -> int:
    """
    Fetch the user's feeds and draft up to max_drafts new articles.

    Returns:
        Number of drafts created
    """
    feeds = db.get_feeds(user.id)
    if not feeds:
        return 0
    max_drafts = min(max_drafts, pending_room(db, user))
    if max_drafts <= 0:
        logger.info(f"User {user.id} is at the pending-draft limit; skipping poll.")
        return 0

    created = 0
    for feed in feeds:
        if created >= max_drafts:
            break
        try:
            articles = await run_in_threadpool(fetch_feed, feed.url)
            for article in articles:
                if created >= max_drafts:
                    break
                article.url = normalize_url(article.url)
                if db.is_url_seen(user.id, article.url):
                    continue
                draft_id, ai_problem = await create_draft_for_article(db, user, article, include_images)
                logger.info(f"Created draft {draft_id} for user {user.id}: {article.title}")
                if ai_problem:
                    logger.warning(f"Draft {draft_id} used the basic template: {ai_problem}")
                created += 1
        except Exception as e:
            logger.error(f"Error processing feed {feed.url} for user {user.id}: {e}", exc_info=True)

    logger.info(f"Polling for user {user.id} complete: {created} new drafts (limit {max_drafts}).")
    return created
