"""Celery tasks. They only carry event IDs: the events table stays the real queue."""

import httpx
from celery import Celery

from app.config import settings
from app.db import SyncSessions, utc_now
from app.delivery import deliver, find_due_events

celery_app = Celery("webhook-inbox", broker=settings.redis_url)
celery_app.conf.update(
    task_ignore_result=True,
    # The httpx timeout limits each network step, not the whole call. This ends a call that
    # drips on for ever, at the moment another worker may take the event anyway.
    task_time_limit=settings.lease_seconds,
    # Keep trying when Redis is away, both at the start and later.
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=None,
    # For publishing. Without a limit, a call to a stopped Redis would try for ever.
    broker_transport_options={"max_retries": 1, "socket_connect_timeout": 2},
    beat_schedule={
        "sweep": {
            "task": "sweep",
            "schedule": settings.sweep_interval_seconds,
            "options": {"expires": settings.sweep_interval_seconds},
        }
    },
)


@celery_app.task(name="deliver_event")
def deliver_event(event_id: str) -> None:
    with httpx.Client(timeout=settings.receiver_timeout_seconds) as client:
        deliver(event_id, SyncSessions, client)


@celery_app.task(name="sweep")
def sweep() -> None:
    with SyncSessions.begin() as session:
        event_ids = find_due_events(session, utc_now())
    for event_id in event_ids:
        # The next sweep finds an unclaimed event again. Letting this message expire keeps a
        # busy worker from collecting many messages for the same event.
        deliver_event.apply_async((event_id,), expires=settings.sweep_interval_seconds)
