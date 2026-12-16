"""Turning articles into drafts for one user, from a pasted link or their feeds."""

import logging
import time
from typing import Optional

from starlette.concurrency import run_in_threadpool

from ..config import settings
from ..crypto import decrypt
from ..db import Database
from ..drafting.generator import generate_post_draft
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
) -> int:
    """Generate a post for the article and save it as one of the user's drafts."""
    # Generation makes blocking network calls; keep them off the event loop.
    post_text = await run_in_threadpool(generate_post_draft, article, user_api_key(user))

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
    return db.create_draft(user.id, draft)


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
                draft_id = await create_draft_for_article(db, user, article, include_images)
                logger.info(f"Created draft {draft_id} for user {user.id}: {article.title}")
                created += 1
        except Exception as e:
            logger.error(f"Error processing feed {feed.url} for user {user.id}: {e}", exc_info=True)

    logger.info(f"Polling for user {user.id} complete: {created} new drafts (limit {max_drafts}).")
    return created
