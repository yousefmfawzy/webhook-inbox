# webhook-inbox

[![tests](https://github.com/yousefmfawzy/webhook-inbox/actions/workflows/tests.yml/badge.svg)](https://github.com/yousefmfawzy/webhook-inbox/actions/workflows/tests.yml)

A small service between a fictional online shop and another system.

1. The shop sends signed order events over HTTP.
2. The service checks the signature, stores each event ID once, and moves the order to its new status.
3. A worker delivers each event to the other system (the receiver). If that fails, it tries again
   for up to 24 hours.

It is written with FastAPI, SQLAlchemy 2, PostgreSQL, Celery and Redis.

Independent demonstration project. Not in production.

```mermaid
flowchart LR
    Shop -- signed event --> API
    API -- 1. store and commit --> DB[(PostgreSQL)]
    API -. 2. event ID .-> Redis[(Redis)]
    Beat -. start a sweep every 5 s .-> Redis
    Redis -.-> Worker
    Worker -- 3. claim and record result --> DB
    Worker -- event + Idempotency-Key --> Receiver
```

## Run it

You need Docker with Compose 2.24 or newer.

```
docker compose up --build
```

This starts everything, with fake settings from `.env.example` and a small demo receiver.

Send a signed event from a second terminal, then look at the result:

```
docker compose exec api python -m demo.send_event --status paid
curl http://localhost:8000/orders/order-1001
docker compose logs receiver
```

To see a retry, run `docker compose stop receiver`, send another event, and run
`docker compose start receiver`. The API documentation is at http://localhost:8000/docs.

## Endpoints

| Request | Answer |
|---|---|
| `POST /webhooks/orders` | 202 new event or exact repeat, 401 bad or old signature, 409 same ID with other content, 413 body too large, 422 invalid body |
| `GET /orders/{order_id}` | 200 with the current status, 404 unknown order |
| `GET /health` | 200 ready, 503 if PostgreSQL is not reachable |

A request has two headers. `X-Webhook-Timestamp` is the time in Unix seconds. `X-Webhook-Signature` is
`sha256=` and the HMAC-SHA256 of `<timestamp>.<raw body>`. [`demo/send_event.py`](demo/send_event.py)
shows how to make them.

## When things fail

| Situation | What happens | Test |
|---|---|---|
| The body was changed, or the signature is wrong or old | 401, and the body is not parsed | `test_security.py`, `test_bad_signature_is_refused_before_parsing` |
| The shop sends the same event again | 202, nothing is stored or sent again | `test_exact_repeat` |
| The same event arrives many times at once | One is stored, the others count as repeats | `test_parallel_duplicates_are_stored_once` |
| The same ID arrives with other content | 409, the first version stays | `test_same_id_with_other_content` |
| "paid" arrives after "shipped" | The event is stored and delivered, the order stays "shipped" | `test_order_never_moves_back` |
| Redis is down when an event arrives | 202, a later sweep finds the event | `test_redis_down_does_not_change_the_answer` |
| The receiver is down | Retries with growing waits | `test_failure_is_tried_again_later`, `test_receiver_is_down_first_and_then_recovers` |
| The receiver stays down for 24 hours | The event is marked `failed` and keeps the last error | `test_retries_stop_after_the_window`, `test_last_answer_is_kept_when_the_window_ends` |
| A worker dies during a delivery | Its lease ends after 60 seconds and another worker takes the event | `test_dead_worker_loses_its_lease` |
| A slow worker comes back after losing its lease | Its result is ignored | `test_late_worker_cannot_overwrite_the_new_owner` |
| The receiver got the event but its answer was lost | The event is sent again with the same key | `test_lost_acknowledgement_sends_the_same_key_again` |

## Design choices and their limits

**The events table is the queue.** PostgreSQL and Redis cannot commit together. So the API commits the
event first and only then sends its ID to Celery. If that message is lost, a sweep finds the event in the
table. The limit: a retry can start a few seconds late, because it waits for the next sweep.

**Claim, call, record.** The worker takes an event in one short transaction, makes the HTTP call with no
transaction open, and records the result in a second one. Each claim raises the attempt number. A result
is only saved if the number is still the same.

**Delivery is at least once.** A worker can die after the receiver got the event and before the result is
saved. The event is then sent again. The receiver must remember the `Idempotency-Key`, which is the event
ID, and ignore repeats.

**No delivery order.** Two events of one order can reach the receiver in any order. The receiver has to
compare the status itself.

**An order only moves forward.** Each status has a rank, and one SQL statement compares and updates it.
There is no "cancelled" status, because an order can be cancelled at almost any step. That needs its own
rules.

**A repeat means the same bytes.** The service compares a hash of the raw body. The same data with other
spacing counts as other content.

**Every failure is retried.** An HTTP 400 gets the same retries as a timeout, because a wrong answer can
come from a receiver that is fixed an hour later. The limit: some hopeless events are tried for a day.

**Clocks must agree.** Signatures and leases use the clock of the server that checks them.

## Left out on purpose

- A way to send a `failed` event again. It stays in the table with its last error.
- Login for `GET /orders/{order_id}`. Add it before anyone else can reach the service.
- A signature on the outgoing request to the receiver.
- More than one shop or secret, and changing a secret without a break.
- Deleting old events, and metrics.

## Tests

The tests need Python 3.12 and an empty PostgreSQL database whose name ends in `_test`. The integration
test also needs Redis, and is skipped without it. On GitHub Actions a skip counts as a failure.

```
pip install -r requirements-dev.txt
export TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/webhook_inbox_test
pytest
```

The exact versions are in `requirements.txt`, made from `pyproject.toml` with `uv pip compile`. The command
is in the first lines of the file.

## Licence

MIT
