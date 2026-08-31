"""Expo push delivery for completed DailyNews digests."""
import logging

import httpx
from sqlalchemy.orm import Session

import config
from models import PushToken

logger = logging.getLogger(__name__)


def send_digest_ready_pushes(user_id: int, content: dict, db: Session) -> None:
    """Send digest-ready notifications and remove invalid device tokens."""
    tokens = db.query(PushToken).filter(PushToken.user_id == user_id).order_by(PushToken.id).all()
    if not tokens:
        return

    payload = [
        {
            "channelId": "digest-ready",
            "to": registered.token,
            "title": "Your DailyNews digest is ready",
            "body": f"{len(content['topics'])} topics refreshed for {content['date']}.",
            "sound": "default",
            "data": {"date": content["date"]},
        }
        for registered in tokens
    ]
    headers = (
        {"Authorization": f"Bearer {config.EXPO_PUSH_ACCESS_TOKEN}"}
        if config.EXPO_PUSH_ACCESS_TOKEN
        else None
    )

    try:
        response = httpx.post(
            config.EXPO_PUSH_URL,
            json=payload,
            headers=headers,
            timeout=10.0,
        )
        response.raise_for_status()
        tickets = response.json()["data"]
        if not isinstance(tickets, list) or len(tickets) != len(tokens):
            raise ValueError("Expo push response tickets do not match registered tokens")
    except Exception:
        logger.exception("digest-ready push delivery failed")
        return

    invalid_tokens = [
        registered
        for registered, ticket in zip(tokens, tickets)
        if isinstance(ticket, dict)
        and ticket.get("status") == "error"
        and isinstance(ticket.get("details"), dict)
        and ticket["details"].get("error") == "DeviceNotRegistered"
    ]
    if invalid_tokens:
        for registered in invalid_tokens:
            db.delete(registered)
        db.commit()
