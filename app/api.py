"""HTTP endpoints."""

import hashlib
import logging
from typing import Annotated

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from kombu.exceptions import OperationalError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.db import AsyncSessions, utc_now
from app.inbox import StoreResult, store_event
from app.models import Order
from app.schemas import EventReceipt, Health, Identifier, OrderEvent, OrderState, OrderStatus
from app.security import is_valid_signature
from app.worker import deliver_event

logger = logging.getLogger(__name__)
app = FastAPI(title="webhook-inbox")


@app.post("/webhooks/orders", status_code=202)
async def receive_order_event(
    request: Request,
    background_tasks: BackgroundTasks,
    # Empty defaults, so that a missing header is a 401 like any other bad signature.
    x_webhook_timestamp: Annotated[str, Header()] = "",
    x_webhook_signature: Annotated[str, Header()] = "",
) -> EventReceipt:
    body = await read_body(request)
    now = utc_now()
    if not is_valid_signature(
        settings.webhook_secret.get_secret_value(),
        x_webhook_timestamp,
        body,
        x_webhook_signature,
        now,
        settings.signature_tolerance_seconds,
    ):
        raise HTTPException(401, "Invalid or expired signature")

    # Parsed here and not by FastAPI, which would parse the body before the signature check.
    try:
        event = OrderEvent.model_validate_json(body)
    except ValidationError as exc:
        details = exc.errors(include_url=False, include_context=False, include_input=False)
        raise HTTPException(422, details) from exc

    async with AsyncSessions.begin() as session:
        result = await store_event(session, event, hashlib.sha256(body).hexdigest(), now)

    # The transaction is committed at this point, so the worker is sure to find the event.
    if result is StoreResult.CONFLICT:
        raise HTTPException(409, "This event ID was already used with other content")
    if result is StoreResult.DUPLICATE:
        return EventReceipt(event_id=event.event_id, result="duplicate")
    # Runs in a thread after the answer is sent: a slow Redis delays neither the shop nor
    # other requests.
    background_tasks.add_task(notify_worker, event.event_id)
    return EventReceipt(event_id=event.event_id, result="accepted")


async def read_body(request: Request) -> bytes:
    # Counted while reading, because the Content-Length header may be missing or wrong.
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > settings.max_body_bytes:
            raise HTTPException(413, "Body too large")
    return bytes(body)


def notify_worker(event_id: str) -> None:
    try:
        deliver_event.delay(event_id)
    except OperationalError:
        # Not an error for the shop: the event is stored and the next sweep will find it.
        logger.warning("Could not reach Redis, event %s waits for the sweep", event_id)


@app.get("/orders/{order_id}")
async def read_order(order_id: Identifier) -> OrderState:
    async with AsyncSessions() as session:
        order = await session.get(Order, order_id)
    if order is None:
        raise HTTPException(404, "Order not found")
    return OrderState(order_id=order.order_id, status=OrderStatus(order.status))


@app.get("/health")
async def health() -> Health:
    # Redis is not checked: without it the API still accepts events, only delivery waits.
    try:
        async with AsyncSessions() as session:
            await session.execute(select(1))
    except SQLAlchemyError as exc:
        raise HTTPException(503, "Database not reachable") from exc
    return Health(status="ok")
