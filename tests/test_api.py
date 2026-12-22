import asyncio
import itertools

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app import api
from app.api import notify_worker as real_notify_worker
from app.models import DeliveryState, Event
from tests.helpers import event_body, signed

pytestmark = pytest.mark.anyio


async def order_status(client: httpx.AsyncClient) -> str:
    return (await client.get("/orders/order-1")).json()["status"]


async def test_new_event_is_stored_and_the_worker_is_told(
    client: httpx.AsyncClient, sessions: sessionmaker[Session], notified: list[str]
) -> None:
    response = await client.post(**signed(event_body()))

    assert response.status_code == 202
    assert response.json() == {"event_id": "evt-1", "result": "accepted"}
    assert notified == ["evt-1"]
    with sessions() as session:
        event = session.get_one(Event, "evt-1")
        assert event.delivery_state == DeliveryState.PENDING
        assert event.payload["total_cents"] == 4500


async def test_worker_is_told_only_after_the_commit(
    client: httpx.AsyncClient, sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    visible_to_worker: list[bool] = []

    def look_up_event(event_id: str) -> None:
        with sessions() as session:
            visible_to_worker.append(session.get(Event, event_id) is not None)

    monkeypatch.setattr(api, "notify_worker", look_up_event)
    await client.post(**signed(event_body()))
    assert visible_to_worker == [True]


async def test_bad_signature_is_refused_before_parsing(client: httpx.AsyncClient) -> None:
    request = signed(b"not json")
    request["headers"]["X-Webhook-Signature"] = "sha256=wrong"
    assert (await client.post(**request)).status_code == 401


async def test_missing_signature(client: httpx.AsyncClient) -> None:
    response = await client.post("/webhooks/orders", content=event_body())
    assert response.status_code == 401


async def test_old_signature(client: httpx.AsyncClient) -> None:
    assert (await client.post(**signed(event_body(), age_seconds=3600))).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff",
        event_body(status="cancelled"),
        event_body(total_cents=-1),
        event_body(event_id="line\nbreak"),
        event_body(surprise=True),
    ],
)
async def test_bad_body(client: httpx.AsyncClient, body: bytes) -> None:
    assert (await client.post(**signed(body))).status_code == 422


async def test_body_too_large(client: httpx.AsyncClient) -> None:
    assert (await client.post(**signed(b"x" * 70_000))).status_code == 413


async def test_exact_repeat(client: httpx.AsyncClient, notified: list[str]) -> None:
    await client.post(**signed(event_body(), age_seconds=10))
    response = await client.post(**signed(event_body()))

    assert response.status_code == 202
    assert response.json()["result"] == "duplicate"
    assert notified == ["evt-1"]


async def test_same_id_with_other_content(client: httpx.AsyncClient) -> None:
    await client.post(**signed(event_body()))
    response = await client.post(**signed(event_body(status="delivered")))

    assert response.status_code == 409
    assert await order_status(client) == "created"


async def test_parallel_duplicates_are_stored_once(
    client: httpx.AsyncClient, sessions: sessionmaker[Session], notified: list[str]
) -> None:
    responses = await asyncio.gather(*(client.post(**signed(event_body())) for _ in range(10)))

    results = sorted(response.json()["result"] for response in responses)
    assert results == ["accepted"] + ["duplicate"] * 9
    assert notified == ["evt-1"]
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(Event)) == 1


@pytest.mark.parametrize("order", list(itertools.permutations(["created", "paid", "shipped"])))
async def test_order_never_moves_back(client: httpx.AsyncClient, order: tuple[str, ...]) -> None:
    for status in order:
        response = await client.post(**signed(event_body(event_id=status, status=status)))
        assert response.status_code == 202
    assert await order_status(client) == "shipped"


async def test_parallel_events_for_one_order(client: httpx.AsyncClient) -> None:
    statuses = ["delivered", "created", "shipped", "paid"]
    requests = [signed(event_body(event_id=status, status=status)) for status in statuses]
    await asyncio.gather(*(client.post(**request) for request in requests))
    assert await order_status(client) == "delivered"


async def test_redis_down_does_not_change_the_answer(
    client: httpx.AsyncClient,
    sessions: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The real function, against a port where nothing listens.
    monkeypatch.setattr(api, "notify_worker", real_notify_worker)
    response = await client.post(**signed(event_body()))

    assert response.status_code == 202
    assert "evt-1 waits for the sweep" in caplog.text
    with sessions() as session:
        assert session.get_one(Event, "evt-1").delivery_state == DeliveryState.PENDING


async def test_unknown_order(client: httpx.AsyncClient) -> None:
    assert (await client.get("/orders/nothing")).status_code == 404


async def test_health(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await client.get("/health")).status_code == 200

    def no_database() -> None:
        raise OperationalError("connect", None, Exception("refused"))

    monkeypatch.setattr(api, "AsyncSessions", no_database)
    assert (await client.get("/health")).status_code == 503
