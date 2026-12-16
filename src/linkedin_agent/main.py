"""Main FastAPI application: multi-user, with Sign in with LinkedIn."""

import logging
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlparse

import feedparser
import httpx
from bs4 import BeautifulSoup
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from .ai.llm_agent import LLMAgent
from .config import settings
from .crypto import encrypt
from .db import Database
from .feeds.normalize import normalize_url
from .linkedin.oauth import (
    exchange_code_for_token,
    fetch_userinfo,
    generate_authorization_url,
    is_token_valid,
)
from .linkedin.posting import (
    post_to_linkedin,
    post_to_linkedin_with_image,
    validate_posting_requirements,
)
from .models import Article, User
from .scheduler import FeedScheduler
from .services.polling import create_draft_for_article, poll_for_user, user_api_key
from .utils.urls import is_public_http_url

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

if not settings.secret_key:
    raise RuntimeError(
        "SECRET_KEY is not set. It signs login sessions and encrypts users' API keys. "
        "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
    )

template_dir = Path(__file__).parent / "web" / "templates"
static_dir = Path(__file__).parent / "web" / "static"
templates = Jinja2Templates(directory=str(template_dir))
templates.env.filters["datetime"] = lambda ts: (
    datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%d %b %Y, %H:%M UTC") if ts else ""
)

db: Optional[Database] = None
scheduler: Optional[FeedScheduler] = None


def get_db() -> Database:
    global db
    if db is None:
        db = Database(settings.db_path, settings.database_url)
    return db


@asynccontextmanager
async def lifespan(app: FastAPI):
    global scheduler
    logger.info("Starting LinkedIn Post Agent")
    scheduler = FeedScheduler(get_db())
    scheduler.start()
    yield
    logger.info("Shutting down LinkedIn Post Agent")
    if scheduler:
        scheduler.stop()
    if db:
        db.close()


app = FastAPI(
    title="LinkedIn Post Agent",
    description="Human-in-the-loop agent for LinkedIn posting",
    version="2.0.0",
    lifespan=lifespan,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="postagent_session",
    max_age=60 * 60 * 24 * 30,
    same_site="lax",
    https_only=settings.secure_cookies,
)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")


# ============== AUTH HELPERS ==============

class NotSignedIn(Exception):
    """Raised by require_user; handled by redirecting to the landing page."""


@app.exception_handler(NotSignedIn)
async def _redirect_to_landing(request: Request, exc: NotSignedIn):
    return RedirectResponse(url="/", status_code=303)


def current_user(request: Request) -> Optional[User]:
    """The signed-in user, or None. An expired LinkedIn token counts as signed out."""
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    user = get_db().get_user(user_id)
    if not user or not is_token_valid(user.token):
        request.session.clear()
        return None
    return user


def require_user(request: Request) -> User:
    user = current_user(request)
    if not user:
        raise NotSignedIn()
    return user


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def verify_csrf(request: Request, csrf_token: str = Form("")) -> None:
    expected = request.session.get("csrf")
    if not expected or not secrets.compare_digest(expected, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token. Reload the page and try again.")


def render(request: Request, name: str, context: Optional[dict] = None, status_code: int = 200):
    ctx = {"user": current_user(request), "csrf_token": csrf_token(request)}
    ctx.update(context or {})
    return templates.TemplateResponse(request, name, ctx, status_code=status_code)


def redirect(path: str, **messages: str) -> RedirectResponse:
    query = "&".join(f"{k}={quote(v)}" for k, v in messages.items())
    return RedirectResponse(url=f"{path}{'&' if '?' in path else '?'}{query}" if query else path, status_code=303)


BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _meta_content(soup: BeautifulSoup, *keys: str) -> Optional[str]:
    """First non-empty <meta> content among property= or name= keys."""
    for key in keys:
        tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
        if tag and tag.get("content", "").strip():
            return tag["content"].strip()
    return None


async def fetch_article_metadata(url: str) -> tuple[Optional[str], str]:
    """Fetch an article's title and description. Returns (title or None, summary)."""
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=BROWSER_HEADERS) as client:
            response = await client.get(url, follow_redirects=True)
        if response.status_code != 200:
            logger.warning(f"Article metadata fetch got HTTP {response.status_code} for {url}")
            return None, ""
        soup = BeautifulSoup(response.text, "html.parser")
        title = _meta_content(soup, "og:title", "twitter:title")
        if not title and soup.title:
            title = soup.title.get_text().strip() or None
        summary = _meta_content(soup, "og:description", "description", "twitter:description") or ""
        return title, summary[:500]
    except Exception as e:
        logger.warning(f"Could not fetch article metadata: {e}")
        return None, ""


def title_from_url(url: str) -> str:
    """Best-effort title from the URL's last path segment, e.g. a Medium slug."""
    slug = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"\.\w+$", "", slug)  # drop .html etc.
    slug = re.sub(r"-[0-9a-f]{8,}$", "", slug)  # drop Medium-style trailing ids
    words = [w for w in re.split(r"[-_]+", slug) if w]
    if not words:
        return urlparse(url).netloc or "Untitled Article"
    text = " ".join(words)
    return text[0].upper() + text[1:]


def oauth_error(request: Request, message: str, detail: str, status_code: int):
    return render(
        request,
        "oauth_error.html",
        {"error_message": message, "error_detail": detail},
        status_code=status_code,
    )


# ============== PAGES ==============

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    user = current_user(request)
    if not user:
        return render(request, "landing.html")

    database = get_db()
    counts = database.count_drafts(user.id)
    q = request.query_params
    return render(
        request,
        "home.html",
        {
            "feeds": [feed.url for feed in database.get_feeds(user.id)],
            "pending_count": counts["PENDING"],
            "posted_count": counts["POSTED"],
            "failed_count": counts["FAILED"],
            "poll_seconds": settings.poll_seconds,
            "article_error": q.get("article_error"),
            "article_success": q.get("article_success"),
            "feed_error": q.get("feed_error"),
            "feed_success": q.get("feed_success"),
        },
    )


@app.get("/drafts", response_class=HTMLResponse)
async def list_drafts(request: Request, status: Optional[str] = None, user: User = Depends(require_user)):
    return render(
        request,
        "drafts.html",
        {
            "drafts": get_db().get_drafts(user.id, status=status),
            "filter_status": status,
            "error": request.query_params.get("error"),
            "success": request.query_params.get("success"),
        },
    )


@app.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, user: User = Depends(require_user)):
    key = user_api_key(user)
    return render(
        request,
        "settings.html",
        {
            "masked_key": f"{key[:4]}…{key[-4:]}" if key and len(key) > 8 else ("set" if key else None),
            "key_unreadable": user.has_ai_key and not key,
            "ai_model": settings.ai_model,
            "error": request.query_params.get("error"),
            "success": request.query_params.get("success"),
        },
    )


# ============== SIGN IN ==============

@app.get("/login")
async def login(request: Request):
    if not settings.linkedin_client_id:
        raise HTTPException(status_code=500, detail="LinkedIn client ID not configured")
    auth_url, state = generate_authorization_url()
    request.session["oauth_state"] = state
    return RedirectResponse(auth_url)


@app.get("/oauth/linkedin/callback")
async def oauth_callback(
    request: Request,
    code: str = None,
    state: str = None,
    error: str = None,
    error_description: str = None,
):
    expected_state = request.session.pop("oauth_state", None)

    if error:
        detail = f"{error}: {error_description}" if error_description else error
        logger.error(f"OAuth error: {detail}")
        return oauth_error(request, "LinkedIn returned an error during sign-in.", detail, 400)
    if not code or not state:
        return oauth_error(
            request,
            "Missing authorization code or state parameter.",
            "The OAuth callback did not include required parameters.",
            400,
        )
    if not expected_state or not secrets.compare_digest(expected_state, state):
        logger.warning("OAuth state mismatch")
        return oauth_error(
            request,
            "Invalid state parameter detected.",
            "Your sign-in session expired or was started in another browser. Please try again.",
            400,
        )

    token = await run_in_threadpool(exchange_code_for_token, code)
    if not token:
        return oauth_error(
            request,
            "Failed to exchange authorization code for access token.",
            "LinkedIn API may be unavailable. Please try again later.",
            500,
        )

    profile = await run_in_threadpool(fetch_userinfo, token.access_token)
    if not profile:
        return oauth_error(
            request,
            "Could not read your LinkedIn profile.",
            "The LinkedIn app needs the 'Sign In with LinkedIn using OpenID Connect' product "
            "and the openid and profile scopes.",
            500,
        )

    user = get_db().upsert_user_from_linkedin(profile, token)

    # Fresh session on sign-in (prevents session fixation).
    request.session.clear()
    request.session["user_id"] = user.id
    logger.info(f"User {user.id} signed in")
    return render(request, "oauth_success.html")


@app.post("/logout", dependencies=[Depends(verify_csrf)])
async def logout(request: Request):
    request.session.clear()
    return RedirectResponse(url="/", status_code=303)


# ============== AI KEY ==============

@app.post("/settings/api-key", dependencies=[Depends(verify_csrf)])
async def save_api_key(api_key: str = Form(...), user: User = Depends(require_user)):
    api_key = api_key.strip()
    if not api_key:
        return redirect("/settings", error="Paste a key first.")

    ok, error = await run_in_threadpool(LLMAgent(api_key).validate_key)
    if not ok:
        return redirect("/settings", error=error)

    get_db().set_groq_key(user.id, encrypt(api_key))
    return redirect("/settings", success="API key saved. New drafts will be written by AI.")


@app.post("/settings/api-key/delete", dependencies=[Depends(verify_csrf)])
async def delete_api_key(user: User = Depends(require_user)):
    get_db().set_groq_key(user.id, None)
    return redirect("/settings", success="API key removed.")


# ============== FEEDS ==============

@app.post("/add-feed", dependencies=[Depends(verify_csrf)])
async def add_feed(feed_url: str = Form(...), user: User = Depends(require_user)):
    feed_url = feed_url.strip()
    if not await run_in_threadpool(is_public_http_url, feed_url):
        return redirect("/", feed_error="Feed URL must be a public http(s) address.")

    try:
        feed = await run_in_threadpool(feedparser.parse, feed_url)
    except Exception as e:
        logger.warning(f"Could not read feed {feed_url}: {e}")
        return redirect("/", feed_error="Could not read that feed.")
    if feed.bozo and not feed.entries:
        return redirect("/", feed_error="Invalid RSS feed URL")

    if not get_db().add_feed(user.id, feed_url):
        return redirect("/", feed_error="Feed already exists")
    return redirect("/", feed_success=f"Feed added: {feed_url[:50]}")


@app.post("/remove-feed", dependencies=[Depends(verify_csrf)])
async def remove_feed(feed_url: str = Form(...), user: User = Depends(require_user)):
    if not get_db().remove_feed(user.id, feed_url):
        return redirect("/", feed_error="Feed not found")
    return redirect("/", feed_success="Feed removed")


# ============== DRAFTS ==============

@app.post("/poll", dependencies=[Depends(verify_csrf)])
async def trigger_poll(include_images: bool = Form(False), user: User = Depends(require_user)):
    database = get_db()
    if not database.get_feeds(user.id):
        return redirect("/", feed_error="Add a feed first.")
    await poll_for_user(database, user, include_images=include_images)
    return RedirectResponse(url="/drafts?status=PENDING", status_code=303)


@app.post("/clear-pending", dependencies=[Depends(verify_csrf)])
async def clear_pending_drafts(user: User = Depends(require_user)):
    deleted = get_db().delete_drafts_by_status(user.id, "PENDING")
    return redirect("/", article_success=f"Cleared {deleted} pending drafts")


@app.post("/add-article", dependencies=[Depends(verify_csrf)])
async def add_article(
    article_url: str = Form(...),
    article_title: str = Form(None),
    include_image: bool = Form(False),
    user: User = Depends(require_user),
):
    database = get_db()
    article_url = article_url.strip()
    if not await run_in_threadpool(is_public_http_url, article_url):
        return redirect("/", article_error="Article URL must be a public http(s) address.")

    try:
        normalized_url = normalize_url(article_url)
        if database.is_url_seen(user.id, normalized_url):
            return redirect("/", article_error="Article already exists")

        fetched_title, summary = await fetch_article_metadata(article_url)
        title = (article_title or "").strip() or fetched_title or title_from_url(article_url)

        article = Article(title=title, url=normalized_url, summary=summary)
        draft_id, ai_problem = await create_draft_for_article(database, user, article, include_image)
        logger.info(f"Created draft {draft_id} for user {user.id}: {article.title}")
        if ai_problem:
            logger.warning(f"Draft {draft_id} used the basic template: {ai_problem}")
            return redirect(
                "/drafts?status=PENDING",
                success=f"Draft created for: {article.title[:50]}",
                error=f"Used the basic template instead of AI. {ai_problem}",
            )
        return redirect("/drafts?status=PENDING", success=f"Draft created for: {article.title[:50]}")

    except Exception as e:
        logger.error(f"Error adding article: {e}", exc_info=True)
        return redirect("/", article_error="Could not create a draft for that article.")


@app.post("/drafts/{draft_id}/approve", dependencies=[Depends(verify_csrf)])
async def approve_draft(draft_id: int, user: User = Depends(require_user)):
    database = get_db()
    draft = database.get_draft(user.id, draft_id)
    if not draft:
        raise HTTPException(status_code=404, detail="Draft not found")
    if draft.status != "PENDING":
        raise HTTPException(status_code=400, detail="Draft is not pending")

    token = user.token
    valid, error = validate_posting_requirements(token)
    if not valid:
        logger.error(f"Posting requirements not met for user {user.id}: {error}")
        return redirect("/drafts", error=error)

    if draft.image_url:
        success, response_text = await run_in_threadpool(
            post_to_linkedin_with_image, token, draft.post_text, draft.image_url, draft.image_attribution
        )
    else:
        success, response_text = await run_in_threadpool(post_to_linkedin, token, draft.post_text)

    if success:
        posted_at = int(time.time())
        database.update_draft_status(
            user.id, draft_id, status="POSTED", posted_at=posted_at, linkedin_response=response_text
        )
        database.mark_url_posted(user.id, draft.url, posted_at)
        logger.info(f"Draft {draft_id} posted for user {user.id}")
        return redirect("/drafts?status=POSTED", success="Posted to LinkedIn.")

    database.update_draft_status(user.id, draft_id, status="FAILED", linkedin_response=response_text)
    logger.error(f"Draft {draft_id} failed to post for user {user.id}")
    return redirect("/drafts?status=FAILED", error="Posting failed. See the error on the draft.")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
