"""Test settings and database fixtures. The settings must exist before `app` is imported."""

import asyncio
import os
from collections.abc import AsyncIterator, Callable

import pytest

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://postgres:postgres@localhost:5432/webhook_inbox_test",
)
os.environ["WEBHOOK_SECRET"] = "test-secret-not-a-real-one"
os.environ["RECEIVER_URL"] = "http://receiver.test/orders"
# Nothing listens on port 1. Only the integration test needs Redis, and it sets its own address.
os.environ["REDIS_URL"] = "redis://127.0.0.1:1/0"

import httpx
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app import api
from app.db import SyncSessions, async_engine, sync_engine


@pytest.fixture(scope="session")
def anyio_backend() -> tuple[str, dict[str, object]]:
    # psycopg cannot use the default event loop of Windows. This one works everywhere.
    return "asyncio", {"loop_factory": asyncio.SelectorEventLoop}


@pytest.fixture(scope="session")
def migrated_database() -> None:
    # The tests empty the tables, so they refuse to touch any other database.
    assert str(sync_engine.url.database).endswith("_test")
    command.upgrade(Config("alembic.ini"), "head")


@pytest.fixture
def sessions(migrated_database: None) -> sessionmaker[Session]:
    with SyncSessions.begin() as session:
        session.execute(text("TRUNCATE events, orders"))
    return SyncSessions


@pytest.fixture
def notified(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Collects the IDs that would have been sent to Celery."""
    event_ids: list[str] = []
    monkeypatch.setattr(api, "notify_worker", event_ids.append)
    return event_ids


@pytest.fixture
async def client(
    anyio_backend: object, sessions: Callable[[], Session], notified: list[str]
) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client
    # Each test has its own event loop, and a connection cannot move to another loop.
    await async_engine.dispose()
