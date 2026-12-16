"""LinkedIn OAuth 2.0 Authorization Code Flow."""

import logging
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

import requests

from ..config import settings
from ..models import LinkedInProfile, Token

logger = logging.getLogger(__name__)

# LinkedIn OAuth endpoints
AUTHORIZE_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
USER_INFO_URL = "https://api.linkedin.com/v2/userinfo"  # OpenID Connect endpoint
REVOKE_URL = "https://www.linkedin.com/oauth/v2/revoke"


def generate_authorization_url(state: Optional[str] = None) -> tuple[str, str]:
    """
    Generate LinkedIn OAuth authorization URL.

    Args:
        state: Optional state parameter for CSRF protection

    Returns:
        Tuple of (authorization_url, state)
    """
    if not state:
        state = secrets.token_urlsafe(32)

    params = {
        "response_type": "code",
        "client_id": settings.linkedin_client_id,
        "redirect_uri": settings.linkedin_redirect_uri,
        "scope": " ".join(settings.get_scope_list()),
        "state": state,
    }

    auth_url = f"{AUTHORIZE_URL}?{urlencode(params)}"
    return auth_url, state


def exchange_code_for_token(code: str) -> Optional[Token]:
    """
    Exchange authorization code for access token.

    Args:
        code: Authorization code from callback

    Returns:
        Token object or None if exchange fails
    """
    try:
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": settings.linkedin_redirect_uri,
            "client_id": settings.linkedin_client_id,
            "client_secret": settings.linkedin_client_secret,
        }

        logger.info("Exchanging authorization code for access token")
        response = requests.post(
            TOKEN_URL,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )

        if response.status_code != 200:
            logger.error(
                f"Token exchange failed: {response.status_code} - {response.text}"
            )
            return None

        token_data = response.json()
        access_token = token_data.get("access_token")
        expires_in = token_data.get("expires_in", 5184000)  # Default 60 days

        if not access_token:
            logger.error("No access token in response")
            return None

        expires_at = int(time.time()) + expires_in

        logger.info("Successfully obtained access token")
        # person_urn is filled in from the userinfo profile at sign-in.
        return Token(access_token=access_token, expires_at=expires_at)

    except Exception as e:
        logger.error(f"Error exchanging code for token: {e}", exc_info=True)
        return None


def fetch_userinfo(access_token: str) -> Optional[LinkedInProfile]:
    """
    Fetch the signed-in member's identity from the OpenID Connect userinfo endpoint.
    Needs the openid and profile scopes (email adds the email address).

    Returns:
        LinkedInProfile, or None if LinkedIn didn't return a member id
    """
    try:
        response = requests.get(
            USER_INFO_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )

        if response.status_code != 200:
            logger.warning(
                f"Failed to fetch user info: {response.status_code} - {response.text}"
            )
            return None

        data = response.json()
        sub = data.get("sub")
        if not sub:
            logger.warning("No 'sub' field in userinfo response")
            return None

        name = data.get("name") or " ".join(
            part for part in (data.get("given_name"), data.get("family_name")) if part
        )
        return LinkedInProfile(
            sub=sub,
            name=name or "",
            email=data.get("email") or "",
            picture_url=data.get("picture") or "",
        )

    except Exception as e:
        logger.warning(f"Error fetching user info: {e}")
        return None


def revoke_token(access_token: str) -> bool:
    """Ask LinkedIn to revoke an access token (best effort, used on account deletion)."""
    try:
        response = requests.post(
            REVOKE_URL,
            data={
                "client_id": settings.linkedin_client_id,
                "client_secret": settings.linkedin_client_secret,
                "token": access_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        if response.status_code != 200:
            logger.warning(f"Token revocation returned HTTP {response.status_code}")
        return response.status_code == 200
    except Exception as e:
        logger.warning(f"Token revocation failed: {type(e).__name__}")
        return False


def is_token_valid(token: Optional[Token]) -> bool:
    """
    Check if a token is valid (not expired).

    Args:
        token: Token object to check

    Returns:
        True if token is valid
    """
    if not token or not token.access_token:
        return False

    current_time = int(time.time())
    # Add 5-minute buffer
    return token.expires_at > (current_time + 300)
