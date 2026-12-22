"""Builds signed requests."""

import json
import os
import time
from typing import Any

from app.security import sign


def event_body(**changes: Any) -> bytes:  # noqa: ANN401
    event = {"event_id": "evt-1", "order_id": "order-1", "status": "created", "total_cents": 4500}
    return json.dumps(event | changes).encode()


def signed(body: bytes, age_seconds: int = 0) -> dict[str, Any]:
    """Arguments for a POST with a valid signature that was made `age_seconds` ago."""
    timestamp = str(int(time.time()) - age_seconds)
    signature = sign(os.environ["WEBHOOK_SECRET"], timestamp, body)
    return {
        "url": "/webhooks/orders",
        "content": body,
        "headers": {"X-Webhook-Timestamp": timestamp, "X-Webhook-Signature": signature},
    }
