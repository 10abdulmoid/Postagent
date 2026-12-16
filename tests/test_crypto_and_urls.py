"""Tests for API key encryption and the public-URL guard."""

import sqlite3

from linkedin_agent.crypto import decrypt, encrypt
from linkedin_agent.db import Database
from linkedin_agent.utils.urls import is_public_http_url


class TestCrypto:
    def test_round_trip(self):
        ciphertext = encrypt("gsk_example_key_123")
        assert ciphertext != "gsk_example_key_123"
        assert decrypt(ciphertext) == "gsk_example_key_123"

    def test_wrong_key_returns_none(self):
        from cryptography.fernet import Fernet

        other = Fernet(Fernet.generate_key()).encrypt(b"gsk_example_key_123").decode()
        assert decrypt(other) is None
        assert decrypt("not-a-token") is None


class TestPublicUrlGuard:
    def test_rejects_internal_addresses(self):
        for url in [
            "http://127.0.0.1/feed",
            "http://localhost:8000/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/",
            "http://192.168.1.1/",
            "http://[::1]/",
        ]:
            assert not is_public_http_url(url), url

    def test_rejects_non_http(self):
        assert not is_public_http_url("file:///etc/passwd")
        assert not is_public_http_url("ftp://example.com/x")
        assert not is_public_http_url("not a url")

    def test_accepts_public_ip(self):
        assert is_public_http_url("https://1.1.1.1/")


class TestLegacyMigration:
    def test_single_user_tables_are_set_aside(self, tmp_path):
        path = tmp_path / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE tokens (id INTEGER PRIMARY KEY, access_token TEXT, expires_at INTEGER, person_urn TEXT);
            CREATE TABLE drafts (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, url TEXT UNIQUE,
                summary TEXT, post_text TEXT, status TEXT, created_at INTEGER);
            CREATE TABLE posted (url TEXT PRIMARY KEY, posted_at INTEGER);
            CREATE INDEX idx_drafts_status ON drafts(status);
            INSERT INTO drafts (title, url, post_text, status, created_at) VALUES ('old', 'https://x', 't', 'PENDING', 1);
            """
        )
        conn.commit()
        conn.close()

        Database(str(path))

        conn = sqlite3.connect(path)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"drafts_legacy", "posted_legacy", "tokens_legacy", "users", "feeds", "drafts"} <= tables
        assert conn.execute("SELECT COUNT(*) FROM drafts_legacy").fetchone()[0] == 1
        columns = [r[1] for r in conn.execute("PRAGMA table_info(drafts)")]
        assert "user_id" in columns
        conn.close()
