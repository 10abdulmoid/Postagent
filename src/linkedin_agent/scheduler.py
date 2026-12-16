"""Background scheduler that polls every user's feeds."""

import asyncio
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from .config import settings
from .db import Database
from .services.polling import poll_for_user

logger = logging.getLogger(__name__)


class FeedScheduler:
    """Background scheduler for polling RSS feeds."""

    def __init__(self, db: Database):
        self.db = db
        self.scheduler = BackgroundScheduler()

    def start(self) -> None:
        self.scheduler.add_job(
            func=self._poll_job,
            trigger=IntervalTrigger(seconds=settings.poll_seconds),
            id="poll_feeds",
            name="Poll every user's RSS feeds and create drafts",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        self.scheduler.start()
        logger.info(f"Scheduler started. Polling every {settings.poll_seconds} seconds.")

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown()
            logger.info("Scheduler stopped")

    def _poll_job(self) -> None:
        """Runs in the scheduler's worker thread, so it gets its own event loop."""
        users = self.db.get_users_with_feeds()
        logger.info(f"Running scheduled feed poll for {len(users)} user(s)")
        for user in users:
            try:
                asyncio.run(poll_for_user(self.db, user))
            except Exception as e:
                logger.error(f"Scheduled poll failed for user {user.id}: {e}", exc_info=True)
