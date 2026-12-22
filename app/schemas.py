"""What the API accepts and returns."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# Only characters that are safe in a URL and in the Idempotency-Key header.
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class OrderStatus(StrEnum):
    """The steps of an order, in order. An order only moves to a later step.

    There is no "cancelled": it can happen at almost any step, so it has no place in a line of
    ranks. It would need its own rules, not one more number.
    """

    CREATED = "created"
    PAID = "paid"
    SHIPPED = "shipped"
    DELIVERED = "delivered"

    @property
    def rank(self) -> int:
        return list(OrderStatus).index(self)


class OrderEvent(BaseModel):
    # An unknown field is an error, so nothing the shop sent is dropped without notice.
    model_config = ConfigDict(extra="forbid")

    event_id: Identifier
    order_id: Identifier
    status: OrderStatus
    total_cents: int = Field(ge=0)


class EventReceipt(BaseModel):
    event_id: str
    result: Literal["accepted", "duplicate"]


class OrderState(BaseModel):
    order_id: str
    status: OrderStatus


class Health(BaseModel):
    status: Literal["ok"]
