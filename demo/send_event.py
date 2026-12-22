"""Signs one order event and sends it. Needs WEBHOOK_SECRET in the environment."""

import argparse
import json
import os
import time
import uuid

import httpx

from app.schemas import OrderStatus
from app.security import sign


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://localhost:8000/webhooks/orders")
    parser.add_argument("--event-id", default=f"evt-{uuid.uuid4()}")
    parser.add_argument("--order-id", default="order-1001")
    parser.add_argument("--status", choices=list(OrderStatus), default=OrderStatus.CREATED)
    args = parser.parse_args()

    event = {
        "event_id": args.event_id,
        "order_id": args.order_id,
        "status": args.status,
        "total_cents": 4500,
    }
    body = json.dumps(event).encode()
    timestamp = str(int(time.time()))
    headers = {
        "X-Webhook-Timestamp": timestamp,
        "X-Webhook-Signature": sign(os.environ["WEBHOOK_SECRET"], timestamp, body),
    }
    response = httpx.post(args.url, content=body, headers=headers)
    print(response.status_code, response.text)
    response.raise_for_status()


if __name__ == "__main__":
    main()
