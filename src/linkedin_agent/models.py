"""Data models for the application."""

from dataclasses import dataclass
from typing import Optional


@dataclass
class Token:
    """OAuth access token with expiration."""

    access_token: str
    expires_at: int  # Unix timestamp
    person_urn: Optional[str] = None


@dataclass
class LinkedInProfile:
    """Identity returned by LinkedIn's OpenID Connect userinfo endpoint."""

    sub: str
    name: str = ""
    email: str = ""
    picture_url: str = ""

    @property
    def person_urn(self) -> str:
        return f"urn:li:person:{self.sub}"


@dataclass
class User:
    """A Postagent account, identified by its LinkedIn member id."""

    id: int
    linkedin_sub: str
    name: str
    email: str
    picture_url: str
    person_urn: Optional[str]
    access_token: Optional[str]
    token_expires_at: int
    groq_key_encrypted: Optional[str]
    created_at: int

    @property
    def token(self) -> Optional[Token]:
        """The user's LinkedIn token in the shape posting.py expects."""
        if not self.access_token:
            return None
        return Token(
            access_token=self.access_token,
            expires_at=self.token_expires_at,
            person_urn=self.person_urn,
        )

    @property
    def has_ai_key(self) -> bool:
        return bool(self.groq_key_encrypted)


@dataclass
class Feed:
    """An RSS/Atom feed a user follows."""

    id: int
    user_id: int
    url: str


@dataclass
class Draft:
    """A draft LinkedIn post."""

    id: Optional[int]
    title: str
    url: str
    summary: str
    post_text: str
    status: str  # PENDING, POSTED, FAILED
    created_at: int
    posted_at: Optional[int] = None
    linkedin_response: Optional[str] = None
    # Image fields (optional)
    image_url: Optional[str] = None
    image_thumb_url: Optional[str] = None
    image_attribution: Optional[str] = None
    user_id: Optional[int] = None


@dataclass
class Article:
    """Parsed article from RSS feed."""

    title: str
    url: str
    summary: str
    published: Optional[int] = None  # Unix timestamp
