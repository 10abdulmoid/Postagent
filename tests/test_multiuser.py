"""End-to-end tests for sign-in, per-user isolation, CSRF and the API key settings."""

import os
import re
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from linkedin_agent import main
from linkedin_agent.db import Database
from linkedin_agent.models import LinkedInProfile, Token

POSTGRES_URL = os.environ.get("TEST_DATABASE_URL", "")


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgres",
            marks=pytest.mark.skipif(not POSTGRES_URL, reason="set TEST_DATABASE_URL to run"),
        ),
    ]
)
def db(request, tmp_path, monkeypatch):
    """Every test here runs on SQLite, and on Postgres when TEST_DATABASE_URL is set."""
    if request.param == "postgres":
        database = Database(database_url=POSTGRES_URL)
        with database._connect() as conn:
            conn.execute("TRUNCATE users, feeds, drafts, posted RESTART IDENTITY CASCADE")
    else:
        database = Database(str(tmp_path / "test.db"))
    monkeypatch.setattr(main, "db", database)
    # Tests use made-up hosts; the guard itself is tested separately.
    monkeypatch.setattr(main, "is_public_http_url", lambda url: True)
    yield database
    database.close()


def sign_in(monkeypatch, sub: str, name: str) -> TestClient:
    """Run the real /login → callback flow with LinkedIn's API calls stubbed."""
    client = TestClient(main.app)  # no `with`: the scheduler isn't started
    monkeypatch.setattr(
        main,
        "exchange_code_for_token",
        lambda code: Token(access_token=f"token-{sub}", expires_at=int(time.time()) + 3600),
    )
    monkeypatch.setattr(
        main, "fetch_userinfo", lambda token: LinkedInProfile(sub=sub, name=name)
    )

    response = client.get("/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    response = client.get(f"/oauth/linkedin/callback?code=abc&state={state}")
    assert response.status_code == 200
    assert name in response.text
    return client


def csrf(client: TestClient) -> str:
    html = client.get("/").text
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def add_article(client: TestClient, url: str, title: str):
    return client.post(
        "/add-article",
        data={"article_url": url, "article_title": title, "csrf_token": csrf(client)},
        follow_redirects=False,
    )


def test_logged_out_sees_landing_and_is_redirected(db):
    client = TestClient(main.app)
    assert "Sign in with LinkedIn" in client.get("/").text
    response = client.get("/drafts", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_callback_rejects_wrong_state(db, monkeypatch):
    client = TestClient(main.app)
    client.get("/login", follow_redirects=False)
    response = client.get("/oauth/linkedin/callback?code=abc&state=forged")
    assert response.status_code == 400
    assert "Invalid state" in response.text


def test_users_only_see_and_approve_their_own_drafts(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    bob = sign_in(monkeypatch, "bob-sub", "Bob")

    assert add_article(alice, "https://example.com/story", "Alice Story").status_code == 303
    alice_user_id = db.upsert_user_from_linkedin(
        LinkedInProfile(sub="alice-sub", name="Alice"),
        Token(access_token="token-alice-sub", expires_at=int(time.time()) + 3600),
    ).id
    [alice_draft] = db.get_drafts(alice_user_id)

    assert "Alice Story" in alice.get("/drafts").text
    assert "Alice Story" not in bob.get("/drafts").text

    # Bob can't approve Alice's draft, even with a valid CSRF token of his own.
    response = bob.post(
        f"/drafts/{alice_draft.id}/approve", data={"csrf_token": csrf(bob)}, follow_redirects=False
    )
    assert response.status_code == 404

    # Bob can draft the same article for himself.
    assert add_article(bob, "https://example.com/story", "Bob Story").status_code == 303
    assert "Bob Story" in bob.get("/drafts").text

    # Alice approving her own draft posts as Alice.
    posted_as = []
    monkeypatch.setattr(
        main, "post_to_linkedin", lambda token, text: posted_as.append(token.person_urn) or (True, "ok")
    )
    response = alice.post(
        f"/drafts/{alice_draft.id}/approve", data={"csrf_token": csrf(alice)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert posted_as == ["urn:li:person:alice-sub"]
    assert db.get_draft(alice_user_id, alice_draft.id).status == "POSTED"


def test_feeds_are_per_user(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    bob = sign_in(monkeypatch, "bob-sub", "Bob")
    monkeypatch.setattr(
        main.feedparser, "parse", lambda url: type("F", (), {"bozo": False, "entries": [1]})()
    )

    response = alice.post(
        "/add-feed",
        data={"feed_url": "https://news.example.org/rss.xml", "csrf_token": csrf(alice)},
        follow_redirects=False,
    )
    assert "feed_success" in response.headers["location"]
    assert "https://news.example.org/rss.xml" in alice.get("/").text
    assert "https://news.example.org/rss.xml" not in bob.get("/").text


def test_post_without_csrf_is_rejected(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    response = alice.post("/add-feed", data={"feed_url": "https://news.example.org/rss.xml"})
    assert response.status_code == 403
    response = alice.post(
        "/add-feed", data={"feed_url": "https://news.example.org/rss.xml", "csrf_token": "wrong"}
    )
    assert response.status_code == 403


def test_api_key_is_validated_and_stored_encrypted(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")

    monkeypatch.setattr(main.LLMAgent, "validate_key", lambda self: (False, "The API key was rejected."))
    response = alice.post("/settings/api-key", data={"api_key": "bad", "csrf_token": csrf(alice)})
    assert "The API key was rejected." in response.text

    monkeypatch.setattr(main.LLMAgent, "validate_key", lambda self: (True, ""))
    response = alice.post(
        "/settings/api-key", data={"api_key": "gsk_realkey_abcd1234", "csrf_token": csrf(alice)}
    )
    assert "API key saved" in response.text
    assert "gsk_…1234" in response.text
    assert "gsk_realkey_abcd1234" not in response.text

    with db._connect() as conn:
        stored = conn.execute("SELECT groq_key_encrypted FROM users").fetchone()["groq_key_encrypted"]
    assert stored and "gsk_realkey" not in stored

    response = alice.post("/settings/api-key/delete", data={"csrf_token": csrf(alice)})
    assert "API key removed" in response.text


def test_logout_ends_session(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    alice.post("/logout", data={"csrf_token": csrf(alice)})
    assert "Sign in with LinkedIn" in alice.get("/").text
