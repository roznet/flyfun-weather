"""Device-token registration for APNs push notifications.

The iOS client registers its APNs device token here after obtaining it from
``registerForRemoteNotifications``, and unregisters on sign-out so a signed-out
device stops receiving another user's briefings.

The token's ``environment`` (``sandbox`` | ``production``) is decided by the
*app build on the device*, not by which server runs — an Xcode debug build's
token is APNs-sandbox and must be sent via the sandbox host. The client reports
it here; the server routes on it at send time (see ``notify/push.py``).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, field_validator, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from flyfun_common.db import current_user_id, get_db

from weatherbrief.db.models import DeviceTokenRow

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/devices", tags=["devices"])

# APNs: 64-200 hex chars (iOS sends lowercase hex, accept either case).
_APNS_TOKEN_RE = re.compile(r"[0-9A-Fa-f]{64,200}")
# FCM: base64url alphabet plus ':', 100 chars up to the device_tokens.token
# column width (String(512)).
_FCM_TOKEN_RE = re.compile(r"[A-Za-z0-9_:\-]{100,512}")


class DeviceRegistration(BaseModel):
    """Payload for registering/upserting an APNs or FCM device token."""

    token: str
    environment: Literal["sandbox", "production"] = "production"
    platform: Literal["ios", "android"] = "ios"

    @field_validator("token")
    @classmethod
    def _strip_token(cls, v: str) -> str:
        return v.strip()

    @model_validator(mode="after")
    def _validate_token_shape(self) -> "DeviceRegistration":
        # Shape check per platform (#1064): anything else is a 422 rather than
        # junk in device_tokens. APNs tokens are hex (32 bytes today; Apple
        # says plan for up to 100). FCM registration tokens are base64url plus
        # ':' (~150-170 chars today); capped at the column's 512.
        pattern = _APNS_TOKEN_RE if self.platform == "ios" else _FCM_TOKEN_RE
        if not pattern.fullmatch(self.token):
            # The app doesn't surface a failed registration, so a too-strict
            # pattern would only show as missing pushes: log the shape (never
            # the token itself).
            logger.warning(
                "Rejected %s device token: length=%d, hex=%s",
                self.platform, len(self.token), all(c in "0123456789abcdefABCDEF" for c in self.token),
            )
            raise ValueError(f"Invalid {self.platform} device token")
        return self


def _find_token(db: Session, token: str) -> DeviceTokenRow | None:
    return db.query(DeviceTokenRow).filter(DeviceTokenRow.token == token).first()


@router.post("", status_code=204)
def register_device(
    body: DeviceRegistration,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Register or update the caller's push device token (APNs or FCM).

    Upserts on the unique ``token``: re-registering the same token (token
    rotation keeps the same value across launches) refreshes its owner,
    environment, platform, and ``updated_at``. A token that moves to a new user
    (device handed over, re-signed-in) is reassigned rather than duplicated.

    The app can send the same new token twice at once (after a sign-in). The
    request that loses the insert race updates the winner's row instead.
    """
    row = _find_token(db, body.token)
    if row is None:
        try:
            with db.begin_nested():
                db.add(
                    DeviceTokenRow(
                        user_id=user_id,
                        token=body.token,
                        environment=body.environment,
                        platform=body.platform,
                    )
                )
        except IntegrityError:
            # FOR UPDATE reads the latest committed row. A plain SELECT would
            # reuse this transaction's snapshot (MySQL REPEATABLE READ), taken
            # before the other request committed, and still find nothing.
            row = (
                db.query(DeviceTokenRow)
                .filter(DeviceTokenRow.token == body.token)
                .with_for_update()
                .first()
            )
            if row is None:
                raise  # not a duplicate token, e.g. the user row is gone
    if row is not None:
        row.user_id = user_id
        row.environment = body.environment
        row.platform = body.platform
        row.updated_at = datetime.now(timezone.utc)
    # Over the per-user device cap: the oldest registrations make way for
    # this one (see ``limits.trim_push_devices``).
    from weatherbrief.api.limits import trim_push_devices

    trim_push_devices(db, user_id, keep_token=body.token)
    logger.info(
        "Registered %s device token for %s (%s)",
        body.platform,
        user_id,
        body.environment,
    )


@router.delete("/{token}", status_code=204)
def unregister_device(
    token: str,
    user_id: str = Depends(current_user_id),
    db: Session = Depends(get_db, scope="function"),
):
    """Unregister a device token (sign-out).

    Only deletes a row the caller owns — a token registered to another user is
    left untouched (idempotent no-op), so one account can't unregister
    another's device.
    """
    db.query(DeviceTokenRow).filter(
        DeviceTokenRow.token == token,
        DeviceTokenRow.user_id == user_id,
    ).delete(synchronize_session=False)
    logger.info("Unregistered device token for %s", user_id)

    # Decay / fail-safe: if that was the user's LAST device and they were
    # push-only (email off), re-enable email so they aren't silently stranded
    # with no working channel (channel invariant).
    from weatherbrief.notify.push import count_user_devices

    if count_user_devices(db, user_id) == 0:
        from weatherbrief.api.preferences import apply_last_device_decay

        if apply_last_device_decay(db, user_id):
            logger.info(
                "Re-enabled briefing email for %s after last device unregister", user_id
            )
