"""Stores an incoming event and moves its order forward, in one transaction."""

from datetime import datetime
from enum import Enum, auto

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DeliveryState, Event, Order
from app.schemas import OrderEvent


class StoreResult(Enum):
    NEW = auto()
    DUPLICATE = auto()
    CONFLICT = auto()


async def store_event(
    session: AsyncSession, event: OrderEvent, payload_hash: str, now: datetime
) -> StoreResult:
    # The primary key decides who is first, not a SELECT before the INSERT: two requests could
    # both pass such a check. If the same ID is being inserted right now, PostgreSQL waits for
    # that transaction to end before it answers.
    new_event_id = await session.scalar(
        insert(Event)
        .values(
            event_id=event.event_id,
            order_id=event.order_id,
            status=event.status,
            payload=event.model_dump(mode="json"),
            payload_hash=payload_hash,
            received_at=now,
            delivery_state=DeliveryState.PENDING,
            attempts=0,
            next_attempt_at=now,
        )
        .on_conflict_do_nothing(index_elements=[Event.event_id])
        .returning(Event.event_id)
    )
    if new_event_id is None:
        stored_hash = await session.scalar(
            select(Event.payload_hash).where(Event.event_id == event.event_id)
        )
        return StoreResult.DUPLICATE if stored_hash == payload_hash else StoreResult.CONFLICT

    await _move_order_forward(session, event)
    return StoreResult.NEW


async def _move_order_forward(session: AsyncSession, event: OrderEvent) -> None:
    # The comparison is inside the UPDATE, where PostgreSQL holds the row lock. Reading the
    # status first and writing it later would let a slow "paid" overwrite a fast "shipped".
    statement = insert(Order).values(
        order_id=event.order_id, status=event.status, status_rank=event.status.rank
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[Order.order_id],
            set_={
                "status": statement.excluded.status,
                "status_rank": statement.excluded.status_rank,
            },
            where=Order.status_rank < statement.excluded.status_rank,
        )
    )
