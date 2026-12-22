"""A stand-in for the service that receives the events. For the demo only."""

from typing import Annotated

from fastapi import FastAPI, Header

app = FastAPI()
# In memory, so it forgets after a restart. A real receiver stores the key in its database, in
# the same transaction as its own work.
seen_keys: set[str] = set()


@app.post("/orders")
def receive(idempotency_key: Annotated[str, Header()]) -> dict[str, str]:
    result = "repeated" if idempotency_key in seen_keys else "processed"
    seen_keys.add(idempotency_key)
    print(f"{result} {idempotency_key}", flush=True)
    return {"result": result}
