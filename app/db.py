"""Two engines on one driver: async for the API, sync for the Celery worker."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings

# pool_pre_ping replaces connections that died while PostgreSQL was restarting.
ENGINE_OPTIONS: dict[str, Any] = {
    "pool_pre_ping": True,
    "connect_args": {"connect_timeout": 5},
}

# Creating an engine opens no connection, so a process only connects with the engine it uses.
# It also means Celery's child processes never share a connection inherited from their parent.
async_engine = create_async_engine(settings.database_url, **ENGINE_OPTIONS)
AsyncSessions = async_sessionmaker(async_engine)

sync_engine = create_engine(settings.database_url, **ENGINE_OPTIONS)
SyncSessions = sessionmaker(sync_engine)


def utc_now() -> datetime:
    return datetime.now(UTC)
