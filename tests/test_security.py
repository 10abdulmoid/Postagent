"""
Security tests: data isolation between users, CSRF, OAuth, secrets at rest, sessions,
SSRF, rate limits and caps, production config, and account deletion.
"""

import logging
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from linkedin_agent import crypto, main
from linkedin_agent.config import Settings, settings
from linkedin_agent.feeds import rss
from linkedin_agent.models import Draft
from linkedin_agent.ratelimit import RateLimiter
from linkedin_agent.services import polling
from linkedin_agent.utils import safe_fetch
from linkedin_agent.utils.redact import redact
from linkedin_agent.utils.safe_fetch import FetchBlocked, FetchFailed, is_public_ip, safe_get
from tests.test_multiuser import csrf, sign_in


# ---------------------------------------------------------------- helpers

@pytest.fixture(autouse=True)
def _no_network_metadata(monkeypatch):
    """Adding an article fetches its page; not in these tests."""
    monkeypatch.setattr(main, "fetch_article_metadata", lambda url: (None, ""))


def user_id(database, sub: str) -> int:
    with database._connect() as conn:
        return conn.execute("SELECT id FROM users WHERE linkedin_sub = ?", (sub,)).fetchone()["id"]


def add_article(client, url, title="A title"):
    return client.post(
        "/add-article",
        data={"article_url": url, "article_title": title, "csrf_token": csrf(client)},
        follow_redirects=False,
    )


def make_draft(database, uid, url, status="PENDING", title="Title"):
    return database.create_draft(
        uid,
        Draft(id=None, title=title, url=url, summary="", post_text="text " + url,
              status=status, created_at=int(time.time())),
    )


@pytest.fixture
def two_users(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    bob = sign_in(monkeypatch, "bob-sub", "Bob")
    return alice, bob, user_id(db, "alice-sub"), user_id(db, "bob-sub")


# ================================================================ 2. data isolation

def test_draft_queries_are_always_scoped_by_user_id():
    """Every query on user-owned tables in db.py filters by user_id (static check)."""
    source = Path(main.__file__).with_name("db.py").read_text(encoding="utf-8")
    statements = re.findall(r'"""(.*?)"""|"((?:SELECT|INSERT|UPDATE|DELETE)[^"]*)"', source, re.S)
    checked = 0
    for block, single in statements:
        sql = (block or single).strip()
        if not re.match(r"(SELECT|INSERT|UPDATE|DELETE)\b", sql) or "CREATE TABLE" in sql:
            continue
        if re.search(r"\b(drafts|feeds|posted)\b", sql) and not sql.startswith("SELECT * FROM users"):
            assert "user_id" in sql, f"unscoped query: {sql[:80]}"
            checked += 1
    assert checked >= 10


def test_a_cannot_see_b_drafts(db, two_users):
    alice, bob, a_id, b_id = two_users
    make_draft(db, b_id, "https://example.com/bob-secret", title="Bob Secret Draft")
    assert "Bob Secret Draft" in bob.get("/drafts").text
    for path in ("/drafts", "/drafts?status=PENDING", "/drafts?status=POSTED", "/"):
        assert "Bob Secret Draft" not in alice.get(path).text
        assert "bob-secret" not in alice.get(path).text


def test_a_cannot_approve_b_draft_by_guessing_ids(db, two_users, monkeypatch):
    alice, bob, a_id, b_id = two_users
    b_draft = make_draft(db, b_id, "https://example.com/bob")
    posted = []
    monkeypatch.setattr(main, "post_to_linkedin", lambda token, text: posted.append(text) or (True, "ok"))
    token = csrf(alice)
    for guess in [b_draft, b_draft + 1, b_draft - 1, 0, 999999]:
        response = alice.post(f"/drafts/{guess}/approve", data={"csrf_token": token}, follow_redirects=False)
        assert response.status_code == 404, guess
    assert posted == []
    assert db.get_draft(b_id, b_draft).status == "PENDING"


def test_a_cannot_remove_b_feed_via_form_field(db, two_users):
    alice, bob, a_id, b_id = two_users
    db.add_feed(b_id, "https://bob.example.org/rss.xml")
    response = alice.post(
        "/remove-feed",
        data={"feed_url": "https://bob.example.org/rss.xml", "csrf_token": csrf(alice)},
        follow_redirects=False,
    )
    assert "Feed%20not%20found" in response.headers["location"]
    assert [f.url for f in db.get_feeds(b_id)] == ["https://bob.example.org/rss.xml"]


def test_clearing_pending_only_deletes_own_drafts(db, two_users):
    alice, bob, a_id, b_id = two_users
    make_draft(db, a_id, "https://example.com/a")
    make_draft(db, b_id, "https://example.com/b")
    alice.post("/clear-pending", data={"csrf_token": csrf(alice)})
    assert db.get_drafts(a_id) == []
    assert len(db.get_drafts(b_id)) == 1


def test_settings_never_show_another_users_key(db, two_users, monkeypatch):
    alice, bob, a_id, b_id = two_users
    db.set_groq_key(b_id, crypto.encrypt("gsk_bobs_private_key_9876"))
    page = alice.get("/settings").text
    assert "9876" not in page and "bobs_private" not in page
    assert "••••9876" in bob.get("/settings").text


def test_poll_uses_only_the_users_own_feeds_and_key(db, two_users, monkeypatch):
    alice, bob, a_id, b_id = two_users
    db.add_feed(a_id, "https://alice.example.org/rss.xml")
    db.add_feed(b_id, "https://bob.example.org/rss.xml")
    db.set_groq_key(a_id, crypto.encrypt("gsk_alice_key_0001"))
    db.set_groq_key(b_id, crypto.encrypt("gsk_bob_key_0002"))
    fetched, keys = [], []
    monkeypatch.setattr(polling, "fetch_feed", lambda url: fetched.append(url) or [])
    monkeypatch.setattr(polling, "draft_post", lambda article, key: keys.append(key) or ("t", None))

    alice.post("/poll", data={"csrf_token": csrf(alice)})
    assert fetched == ["https://alice.example.org/rss.xml"]

    from linkedin_agent.models import Article
    monkeypatch.setattr(polling, "fetch_feed", lambda url: [Article("T", "https://example.com/x", "")])
    alice.post("/poll", data={"csrf_token": csrf(alice)})
    assert keys == ["gsk_alice_key_0001"]


# ================================================================ 5. CSRF

POST_FORMS = {
    "/logout": {},
    "/settings/api-key": {"api_key": "gsk_x"},
    "/settings/api-key/delete": {},
    "/account/delete": {"confirm": "DELETE"},
    "/add-feed": {"feed_url": "https://example.org/rss"},
    "/remove-feed": {"feed_url": "https://example.org/rss"},
    "/poll": {},
    "/clear-pending": {},
    "/add-article": {"article_url": "https://example.org/a"},
    "/drafts/{draft_id}/approve": {},
}


def test_every_post_route_has_the_csrf_dependency():
    post_routes = {
        route.path
        for route in main.app.routes
        if isinstance(route, APIRoute) and "POST" in route.methods
    }
    assert post_routes == set(POST_FORMS), "a POST route was added or removed: update POST_FORMS"
    for route in main.app.routes:
        if isinstance(route, APIRoute) and "POST" in route.methods:
            calls = [d.call for d in route.dependant.dependencies]
            assert main.verify_csrf in calls, route.path


@pytest.mark.parametrize("path", sorted(POST_FORMS))
def test_post_without_or_with_wrong_or_foreign_csrf_token_is_refused(db, two_users, path):
    alice, bob, a_id, b_id = two_users
    url = path.replace("{draft_id}", str(make_draft(db, a_id, "https://example.com/c" + path)))
    form = POST_FORMS[path]
    for token in (None, "", "wrong", csrf(bob)):
        data = dict(form) if token is None else {**form, "csrf_token": token}
        response = alice.post(url, data=data, follow_redirects=False)
        assert response.status_code == 403, (path, token)
    assert db.get_user(a_id) is not None  # nothing happened (e.g. no account deletion)


# ================================================================ 6. OAuth

def test_oauth_state_is_single_use(db, monkeypatch):
    client = sign_in(monkeypatch, "alice-sub", "Alice")
    client.post("/logout", data={"csrf_token": csrf(client)})
    from urllib.parse import parse_qs, urlparse
    state = parse_qs(urlparse(client.get("/login", follow_redirects=False).headers["location"]).query)["state"][0]
    assert client.get(f"/oauth/linkedin/callback?code=abc&state={state}").status_code == 200
    client.post("/logout", data={"csrf_token": csrf(client)})
    replay = client.get(f"/oauth/linkedin/callback?code=abc&state={state}")
    assert replay.status_code == 400 and "Invalid state" in replay.text


def test_oauth_errors_do_not_leak_details(db, caplog):
    client = TestClient(main.app)
    client.get("/login", follow_redirects=False)
    response = client.get(
        "/oauth/linkedin/callback?error=invalid_scope_error"
        "&error_description=Scope%20w_member_social%20not%20authorized%20for%20client%20abc"
    )
    assert response.status_code == 400
    assert "invalid_scope_error" not in response.text
    assert "w_member_social" not in response.text
    assert any("invalid_scope_error" in r.getMessage() for r in caplog.records)  # logged server-side


def test_oauth_callback_never_redirects_elsewhere(db, monkeypatch):
    client = sign_in(monkeypatch, "alice-sub", "Alice")
    client.post("/logout", data={"csrf_token": csrf(client)})
    from urllib.parse import parse_qs, urlparse
    state = parse_qs(urlparse(client.get("/login", follow_redirects=False).headers["location"]).query)["state"][0]
    response = client.get(
        f"/oauth/linkedin/callback?code=abc&state={state}&next=https://evil.example/&redirect_uri=https://evil.example/",
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert "location" not in response.headers
    assert "evil.example" not in response.text


# ================================================================ 3. secrets at rest

def test_linkedin_token_is_encrypted_in_the_database(db, monkeypatch):
    sign_in(monkeypatch, "alice-sub", "Alice")
    with db._connect() as conn:
        stored = conn.execute("SELECT access_token FROM users").fetchone()["access_token"]
    assert stored.startswith(crypto.FERNET_PREFIX) and "token-alice-sub" not in stored
    assert db.get_user(user_id(db, "alice-sub")).access_token == "token-alice-sub"


def test_migration_encrypts_plaintext_tokens_and_reencrypts_old_keys(db):
    legacy = crypto._derived_from_secret_key()
    old_groq = legacy.encrypt(b"gsk_old_style_key_1111").decode()
    with db._connect() as conn:
        conn.execute(
            "INSERT INTO users (linkedin_sub, access_token, token_expires_at, groq_key_encrypted, created_at) "
            "VALUES ('legacy', 'AQplaintext-linkedin-token', ?, ?, 0)",
            (int(time.time()) + 3600, old_groq),
        )
    counts = db.migrate_secrets()
    assert counts == {"tokens_encrypted": 1, "secrets_reencrypted": 1, "unreadable": 0}

    with db._connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE linkedin_sub = 'legacy'").fetchone()
    assert crypto.is_current(row["access_token"]) and "plaintext" not in row["access_token"]
    assert crypto.is_current(row["groq_key_encrypted"])
    assert crypto.decrypt(row["groq_key_encrypted"]) == "gsk_old_style_key_1111"
    assert db.get_user(row["id"]).access_token == "AQplaintext-linkedin-token"

    # Idempotent.
    assert db.migrate_secrets() == {"tokens_encrypted": 0, "secrets_reencrypted": 0, "unreadable": 0}


def test_key_rotation_reencrypts_with_the_new_key(db, monkeypatch):
    uid = db.upsert_user_from_linkedin(
        __import__("linkedin_agent.models", fromlist=["LinkedInProfile"]).LinkedInProfile(sub="r"),
        __import__("linkedin_agent.models", fromlist=["Token"]).Token("AQtok", int(time.time()) + 3600),
    ).id
    new_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "encryption_key", f"{new_key},{settings.encryption_key}")
    assert db.migrate_secrets()["secrets_reencrypted"] == 1
    monkeypatch.setattr(settings, "encryption_key", new_key)  # old key removed
    assert db.get_user(uid).access_token == "AQtok"


def test_unreadable_token_means_signed_out(db, monkeypatch):
    sign_in(monkeypatch, "alice-sub", "Alice")
    monkeypatch.setattr(settings, "encryption_key", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "secret_key", "a-different-secret-key-so-legacy-fails-too")
    assert db.get_user(user_id(db, "alice-sub")).access_token is None


def test_secrets_never_reach_the_logs(db, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    monkeypatch.setattr(main.LLMAgent, "validate_key", lambda self: (True, ""))
    alice.post("/settings/api-key", data={"api_key": "gsk_super_secret_value_42", "csrf_token": csrf(alice)})
    logging.getLogger("test").error("leak attempt gsk_super_secret_value_42 Bearer AQabcdefghijklmnop")
    everything = "\n".join(r.getMessage() for r in caplog.records)
    assert "gsk_super_secret_value_42" not in everything
    assert "AQabcdefghijklmnop" not in everything


def test_redact_patterns():
    assert "gsk_abcdefghijkl" not in redact("key gsk_abcdefghijkl")
    assert "s3cret" not in redact("postgresql://neondb_owner:s3cret@ep-x.neon.tech/db")
    assert "zzz" not in redact('{"access_token": "zzzzzzzzzz"}')
    assert "AQ" + "x" * 50 not in redact("token AQ" + "x" * 50)


# ================================================================ 4. sessions and config

def test_session_cookie_flags(db, monkeypatch):
    client = TestClient(main.app)
    monkeypatch.setattr(main, "exchange_code_for_token",
                        lambda code: __import__("linkedin_agent.models", fromlist=["Token"]).Token("t", int(time.time()) + 3600))
    monkeypatch.setattr(main, "fetch_userinfo",
                        lambda token: __import__("linkedin_agent.models", fromlist=["LinkedInProfile"]).LinkedInProfile(sub="s"))
    from urllib.parse import parse_qs, urlparse
    state = parse_qs(urlparse(client.get("/login", follow_redirects=False).headers["location"]).query)["state"][0]
    cookie = client.get(f"/oauth/linkedin/callback?code=c&state={state}").headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and f"max-age={main.SESSION_MAX_AGE}" in cookie


def test_production_forces_secure_cookies_and_requires_keys():
    prod = Settings(_env_file=None, app_env="production", secret_key="x" * 40, encryption_key="")
    assert prod.cookies_secure
    assert any("ENCRYPTION_KEY is not set" in p for p in prod.config_problems())
    assert any("at least 32" in p for p in Settings(_env_file=None, app_env="production", secret_key="short",
                                                     encryption_key=Fernet.generate_key().decode()).config_problems())
    assert any("not a valid Fernet key" in p for p in Settings(_env_file=None, secret_key="x" * 40,
                                                                encryption_key="nope").config_problems())
    assert any("SECRET_KEY is not set" in p for p in Settings(_env_file=None, secret_key="").config_problems())
    ok = Settings(_env_file=None, app_env="production", secret_key="x" * 40,
                  encryption_key=Fernet.generate_key().decode())
    assert ok.config_problems() == []
    assert not Settings(_env_file=None, app_env="development", secret_key="dev").cookies_secure


def test_logout_clears_session(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    response = alice.post("/logout", data={"csrf_token": csrf(alice)}, follow_redirects=False)
    assert response.status_code == 303
    assert "Sign in with LinkedIn" in alice.get("/").text
    assert alice.get("/settings", follow_redirects=False).status_code == 303


# ================================================================ 7. SSRF and input safety

@pytest.mark.parametrize("address,public", [
    ("8.8.8.8", True), ("1.1.1.1", True), ("2606:4700:4700::1111", True),
    ("127.0.0.1", False), ("127.8.9.10", False), ("0.0.0.0", False), ("::", False), ("::1", False),
    ("169.254.169.254", False), ("10.1.2.3", False), ("172.16.0.1", False), ("172.31.255.255", False),
    ("192.168.0.1", False), ("100.64.0.1", False), ("fc00::1", False), ("fe80::1", False),
    ("::ffff:127.0.0.1", False), ("::ffff:10.0.0.1", False), ("2002:7f00:1::", False),
    ("224.0.0.1", False), ("255.255.255.255", False), ("not-an-ip", False),
])
def test_is_public_ip(address, public):
    assert is_public_ip(address) is public


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_address[1]
        if self.path == "/ok":
            self._send(b"<html><title>internal secret</title></html>")
        elif self.path == "/big":
            self._send(b"x" * (3 * 1024 * 1024))
        elif self.path == "/redirect-internal":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{port}/ok")
            self.end_headers()
        elif self.path == "/redirect-file":
            self.send_response(302)
            self.send_header("Location", "file:///etc/passwd")
            self.end_headers()
        elif self.path == "/slow":
            self.send_response(200)
            self.end_headers()
            for _ in range(10):
                self.wfile.write(b"x" * 10)
                self.wfile.flush()
                time.sleep(0.3)

    def _send(self, body):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def local_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


@pytest.fixture
def pretend_public(monkeypatch):
    """Make the host public.test resolve to the local test server, as if it were public."""
    real = safe_fetch.resolve_public
    monkeypatch.setattr(
        safe_fetch, "resolve_public",
        lambda host, port: ["127.0.0.1"] if host == "public.test" else real(host, port),
    )


def test_internal_addresses_are_blocked(local_server):
    for url in (f"http://127.0.0.1:{local_server}/ok", f"http://localhost:{local_server}/ok",
                "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://[::1]/",
                "http://10.0.0.1/", "http://192.168.1.1/"):
        with pytest.raises(FetchBlocked):
            safe_get(url, max_bytes=1000)


def test_non_http_schemes_and_credentials_are_blocked():
    for url in ("file:///etc/passwd", "ftp://example.com/x", "gopher://example.com/",
                "javascript:alert(1)", "http://user:pass@example.com/", "http://" + "a" * 3000 + ".com/"):
        with pytest.raises(FetchBlocked):
            safe_get(url, max_bytes=1000)


def test_redirects_are_rechecked(local_server, pretend_public):
    assert safe_get(f"http://public.test:{local_server}/ok", max_bytes=1000).status_code == 200
    with pytest.raises(FetchBlocked):
        safe_get(f"http://public.test:{local_server}/redirect-internal", max_bytes=1000)
    with pytest.raises(FetchBlocked):
        safe_get(f"http://public.test:{local_server}/redirect-file", max_bytes=1000)


def test_response_size_and_time_are_limited(local_server, pretend_public):
    result = safe_get(f"http://public.test:{local_server}/big", max_bytes=1000)
    assert result.truncated and len(result.content) == 1000
    with pytest.raises(FetchFailed):
        safe_get(f"http://public.test:{local_server}/big", max_bytes=1000, truncate=False)
    with pytest.raises(FetchFailed):
        safe_get(f"http://public.test:{local_server}/slow", max_bytes=10_000, deadline_seconds=0.5)


def test_feeds_are_downloaded_safely_not_by_feedparser(monkeypatch):
    seen = []
    monkeypatch.setattr(rss.feedparser, "parse", lambda data, **kw: seen.append(type(data)) or rss.feedparser.FeedParserDict(entries=[], bozo=0))
    with pytest.raises(FetchBlocked):
        rss.download_and_parse("http://127.0.0.1/feed.xml")
    assert seen == []  # feedparser never got a URL to fetch itself
    assert rss.fetch_feed("http://169.254.169.254/feed") == []


def test_feed_links_must_be_http():
    for link in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,<script>", ""):
        assert rss._parse_entry({"title": "t", "link": link}) is None
    assert rss._parse_entry({"title": "t", "link": "https://example.com/a"}) is not None


def test_user_content_is_escaped_and_links_filtered(db, two_users):
    alice, bob, a_id, b_id = two_users
    db.create_draft(a_id, Draft(id=None, title="<script>alert('t')</script>", url="javascript:alert(1)",
                                summary="", post_text="<img src=x onerror=alert(1)>", status="PENDING",
                                created_at=int(time.time())))
    page = alice.get("/drafts").text
    assert "<script>alert('t')</script>" not in page and "&lt;script&gt;" in page
    assert "<img src=x onerror" not in page
    assert 'href="javascript:' not in page
    assert main.templates.env.autoescape is not False
    templates_dir = Path(main.__file__).parent / "web" / "templates"
    for template in templates_dir.glob("*.html"):
        assert "|safe" not in template.read_text(encoding="utf-8").replace(" ", ""), template.name


# ================================================================ 8. rate limits and caps

def test_rate_limiter_windows():
    limiter = RateLimiter()
    for i in range(5):
        assert limiter.hit("approve", "u1", now=1000.0 + i) is None
    assert limiter.hit("approve", "u1", now=1005.0) is not None  # 6th within a minute
    assert limiter.hit("approve", "u2", now=1005.0) is None  # other users unaffected
    assert limiter.hit("approve", "u1", now=1061.0) is None  # window passed


def test_add_article_is_rate_limited(db, two_users):
    alice, bob, a_id, b_id = two_users
    for i in range(5):
        assert "Draft%20created" in add_article(alice, f"https://example.com/{i}").headers["location"]
    location = add_article(alice, "https://example.com/6").headers["location"]
    assert "Too%20many%20requests" in location
    assert "Draft%20created" in add_article(bob, "https://example.com/6").headers["location"]


def test_approve_is_rate_limited(db, two_users, monkeypatch):
    alice, bob, a_id, b_id = two_users
    monkeypatch.setattr(main, "post_to_linkedin", lambda token, text: (True, "ok"))
    token = csrf(alice)
    results = [
        alice.post(f"/drafts/{make_draft(db, a_id, f'https://example.com/p{i}')}/approve",
                   data={"csrf_token": token}, follow_redirects=False).headers["location"]
        for i in range(6)
    ]
    assert all("Posted" in r for r in results[:5])
    assert "Too%20many%20requests" in results[5]


def test_login_is_rate_limited_per_ip(db):
    client = TestClient(main.app)
    for _ in range(10):
        assert client.get("/login", follow_redirects=False).status_code == 307
    assert client.get("/login", follow_redirects=False).status_code == 429
    other = TestClient(main.app, headers={"X-Forwarded-For": "203.0.113.9"})
    assert other.get("/login", follow_redirects=False).status_code == 307


def test_feed_and_pending_draft_caps(db, two_users, monkeypatch):
    alice, bob, a_id, b_id = two_users
    monkeypatch.setattr(settings, "max_feeds_per_user", 1)
    monkeypatch.setattr(settings, "max_pending_drafts_per_user", 1)
    monkeypatch.setattr(main, "download_and_parse", lambda url: type("F", (), {"bozo": False, "entries": [1]})())
    token = csrf(alice)
    assert "feed_success" in alice.post("/add-feed", data={"feed_url": "https://a.example/1", "csrf_token": token},
                                        follow_redirects=False).headers["location"]
    assert "up%20to%201%20feeds" in alice.post("/add-feed", data={"feed_url": "https://a.example/2", "csrf_token": token},
                                               follow_redirects=False).headers["location"]

    assert "Draft%20created" in add_article(alice, "https://example.com/first").headers["location"]
    assert "pending%20drafts" in add_article(alice, "https://example.com/second").headers["location"]
    from linkedin_agent.models import Article
    monkeypatch.setattr(polling, "fetch_feed", lambda url: [Article("T", f"https://example.com/f{i}", "") for i in range(5)])
    import asyncio
    assert asyncio.run(polling.poll_for_user(db, db.get_user(a_id))) == 0


def test_old_drafts_are_pruned(db, two_users):
    alice, bob, a_id, b_id = two_users
    for i in range(5):
        make_draft(db, a_id, f"https://example.com/old{i}", status="POSTED")
    make_draft(db, a_id, "https://example.com/pending", status="PENDING")
    make_draft(db, b_id, "https://example.com/bobs", status="POSTED")
    assert db.prune_drafts(a_id, keep=2) == 3
    statuses = sorted(d.status for d in db.get_drafts(a_id))
    assert statuses == ["PENDING", "POSTED", "POSTED"]
    assert len(db.get_drafts(b_id)) == 1


# ================================================================ 10. production config

def test_api_docs_are_disabled(db):
    client = TestClient(main.app)
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"):
        assert client.get(path).status_code == 404, path


def test_security_headers(db):
    response = TestClient(main.app).get("/")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert response.headers["cache-control"] == "no-store"


def test_errors_show_no_stack_trace(db, monkeypatch):
    alice = sign_in(monkeypatch, "alice-sub", "Alice")
    client = TestClient(main.app, raise_server_exceptions=False)
    client.cookies = alice.cookies

    def boom():
        raise RuntimeError("internal detail /secret/path")

    assert main.app.debug is False
    monkeypatch.setattr(main, "get_db", boom)
    response = client.get("/")
    assert response.status_code == 500
    assert "internal detail" not in response.text and "Traceback" not in response.text


# ================================================================ 11. account deletion

def test_delete_account_removes_everything_and_only_that(db, two_users, monkeypatch):
    alice, bob, a_id, b_id = two_users
    revoked = []
    monkeypatch.setattr(main, "revoke_token", lambda token: revoked.append(token) or True)
    for uid in (a_id, b_id):
        db.add_feed(uid, f"https://feed.example/{uid}")
        db.set_groq_key(uid, crypto.encrypt(f"gsk_key_of_user_{uid}"))
        make_draft(db, uid, f"https://example.com/{uid}")
        db.mark_url_posted(uid, f"https://example.com/posted{uid}", 1)

    # Needs the typed confirmation.
    alice.post("/account/delete", data={"confirm": "yes", "csrf_token": csrf(alice)})
    assert db.get_user(a_id) is not None

    response = alice.post("/account/delete", data={"confirm": "DELETE", "csrf_token": csrf(alice)},
                          follow_redirects=False)
    assert response.status_code == 303
    assert revoked == ["token-alice-sub"]
    with db._connect() as conn:
        for table, column in (("users", "id"), ("feeds", "user_id"), ("drafts", "user_id"), ("posted", "user_id")):
            assert conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {column} = ?", (a_id,)).fetchone()["n"] == 0
            assert conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {column} = ?", (b_id,)).fetchone()["n"] == 1
    assert "Sign in with LinkedIn" in alice.get("/").text
    assert db.get_user(b_id).groq_key_encrypted is not None
