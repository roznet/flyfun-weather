"""User-facing API token management.

Signed-in users can create, list, and revoke their own API tokens. Tokens are
used for MCP server authentication and other programmatic access.

Creating and revoking need a signed-in session (web cookie or the apps'
session JWT, ``require_first_party_session``): an ``ff_`` token cannot mint or
revoke tokens. Creation goes through ``flyfun_common.tokens.issue_api_token``
(365-day expiry, at most ``MAX_TOKENS_PER_USER`` live tokens: 409, at most
``MAX_TOKENS_PER_DAY`` created per 24 h: 429). Revoking an OAuth-issued token
(a connected app such as Claude) disconnects that app: every access and
refresh token it holds for the user is revoked.
"""

from __future__ import annotations

import logging
import unicodedata
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from flyfun_common.db import current_user_id, get_db
from flyfun_common.db.deps import require_first_party_session
from flyfun_common.db.models import ApiTokenRow
from flyfun_common.tokens import (
    DEFAULT_API_TOKEN_TTL,
    issue_api_token,
    revoke_api_token,
    revoke_oauth_grant,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/tokens", tags=["tokens"])

MAX_TOKENS_PER_USER = 5
MAX_TOKENS_PER_DAY = 10
TOKEN_TTL = DEFAULT_API_TOKEN_TTL  # 365 days


MAX_TOKEN_NAME_LENGTH = 100


class CreateTokenRequest(BaseModel):
    name: str = Field(description="A label for this token (e.g. 'Claude Desktop MCP')")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        # A short plain label (#1064): it's escaped at render, but markup or
        # control characters have no business in it.
        v = v.strip()
        if not v:
            raise ValueError("Token name must not be empty")
        if len(v) > MAX_TOKEN_NAME_LENGTH:
            raise ValueError(f"Token name must be at most {MAX_TOKEN_NAME_LENGTH} characters")
        # Cc: control characters; Cf: invisible format characters (bidi
        # overrides, zero-width), which can make a label read as something else.
        if any(c in "<>" or unicodedata.category(c) in ("Cc", "Cf") for c in v):
            raise ValueError("Token name must not contain '<', '>' or control characters")
        return v


class TokenResponse(BaseModel):
    """Returned after creating a token — includes the plaintext (shown once)."""
    id: int
    name: str
    token: str
    created_at: str
    expires_at: str | None = None


class TokenListItem(BaseModel):
    """Token metadata for listing — never includes the plaintext."""
    id: int
    name: str
    created_at: str
    last_used_at: str | None = None
    # None: never expires (tokens created before expiry was introduced).
    expires_at: str | None = None
    # True for a token issued to a connected app (OAuth), e.g. Claude.
    connected_app: bool = False


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


@router.post("", response_model=TokenResponse, status_code=201)
def create_token(
    body: CreateTokenRequest,
    user_id: str = Depends(require_first_party_session),
    db: Session = Depends(get_db, scope="function"),
):
    """Create a new API token for the current user.

    The plaintext token is returned exactly once — it cannot be retrieved later.
    """
    row, plaintext = issue_api_token(
        db,
        user_id,
        body.name,
        expires_in=TOKEN_TTL,
        max_active=MAX_TOKENS_PER_USER,
        max_per_day=MAX_TOKENS_PER_DAY,
    )
    return TokenResponse(
        id=row.id,
        name=row.name,
        token=plaintext,
        created_at=_iso(row.created_at),
        expires_at=_iso(row.expires_at),
    )


@router.get("", response_model=list[TokenListItem])
def list_tokens(
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """List all active (non-revoked) tokens for the current user."""
    rows = (
        db.query(ApiTokenRow)
        .filter(ApiTokenRow.user_id == user_id, ApiTokenRow.revoked == False)  # noqa: E712
        .order_by(ApiTokenRow.created_at.desc())
        .all()
    )
    return [
        TokenListItem(
            id=row.id,
            name=row.name,
            created_at=_iso(row.created_at),
            last_used_at=_iso(row.last_used_at),
            expires_at=_iso(row.expires_at),
            connected_app=row.oauth_client_id is not None,
        )
        for row in rows
    ]


@router.delete("/{token_id}", status_code=204)
def revoke_token(
    token_id: int,
    user_id: str = Depends(require_first_party_session),
    db: Session = Depends(get_db, scope="function"),
):
    """Revoke one of the current user's tokens.

    A connected app's token disconnects the app: all its access and refresh
    tokens for this user go, so it cannot mint a new one. Any other token is
    revoked on its own.
    """
    token_row = (
        db.query(ApiTokenRow)
        .filter(
            ApiTokenRow.id == token_id,
            ApiTokenRow.user_id == user_id,
            ApiTokenRow.revoked == False,  # noqa: E712
        )
        .first()
    )
    if not token_row:
        raise HTTPException(status_code=404, detail="Token not found or already revoked")

    if token_row.oauth_client_id:
        revoke_oauth_grant(db, user_id, token_row.oauth_client_id)
        logger.info(
            "User %s disconnected OAuth client %s (token id=%d)",
            user_id, token_row.oauth_client_id, token_id,
        )
    else:
        revoke_api_token(db, token_row)
        logger.info("User %s revoked API token id=%d", user_id, token_id)
