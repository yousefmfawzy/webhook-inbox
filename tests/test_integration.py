"""The real thing: API, Celery worker and beat as processes, with PostgreSQL and Redis."""

import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
import redis
from sqlalchemy.orm import Session, sessionmaker

from app.models import DeliveryState, Event
from tests.helpers import event_body, signed

REDIS_URL = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15")


@pytest.fixture
def redis_url() -> str:
    try:
        redis.Redis.from_url(REDIS_URL, socket_connect_timeout=1).ping()
    except redis.RedisError:
        # GitHub Actions sets this, so the test cannot be skipped there without anyone noticing.
        if os.environ.get("REQUIRE_INTEGRATION_TEST"):
            pytest.fail("Redis is not reachable")
        pytest.skip("Redis is not reachable")
    return REDIS_URL


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until(condition: Callable[[], bool], timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "Gave up waiting"
        time.sleep(0.2)


@contextmanager
def running(*commands: list[str], env: dict[str, str]) -> Iterator[None]:
    processes = [
        subprocess.Popen([sys.executable, "-m", *command], env=os.environ | env)
        for command in commands
    ]
    try:
        yield
    finally:
        for process in processes:
            process.terminate()
        for process in processes:
            process.wait(timeout=20)


def test_receiver_is_down_first_and_then_recovers(
    sessions: sessionmaker[Session], redis_url: str, tmp_path: os.PathLike[str]
) -> None:
    api_port, receiver_port = free_port(), free_port()
    received_keys: list[str] = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            self.rfile.read(int(self.headers["Content-Length"]))
            received_keys.append(self.headers["Idempotency-Key"])
            self.send_response(200)
            self.end_headers()

    def event() -> Event:
        with sessions() as session:
            return session.get_one(Event, "evt-1")

    def api_is_ready() -> bool:
        try:
            return api.get("/health").status_code == 200
        except httpx.TransportError:
            return False

    env = {
        "REDIS_URL": redis_url,
        "RECEIVER_URL": f"http://127.0.0.1:{receiver_port}/orders",
        "RETRY_BASE_SECONDS": "1",
        "SWEEP_INTERVAL_SECONDS": "1",
    }
    celery = ["celery", "-A", "app.worker:celery_app"]
    # The loop is named because psycopg cannot use the default one of Windows.
    serve = [
        "uvicorn",
        "app.api:app",
        "--port",
        str(api_port),
        "--loop",
        "asyncio:SelectorEventLoop",
    ]
    with (
        httpx.Client(base_url=f"http://127.0.0.1:{api_port}") as api,
        running(
            serve,
            [*celery, "worker", "--pool", "solo"],
            [*celery, "beat", "--schedule", os.path.join(tmp_path, "schedule")],
            env=env,
        ),
    ):
        wait_until(api_is_ready)
        assert api.post(**signed(event_body())).status_code == 202

        # Nothing listens on the receiver's port yet.
        wait_until(lambda: event().last_error is not None)
        assert event().delivery_state != DeliveryState.DELIVERED

        with HTTPServer(("127.0.0.1", receiver_port), Receiver) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            wait_until(lambda: event().delivery_state == DeliveryState.DELIVERED)
            server.shutdown()

    assert event().attempts >= 2
    assert received_keys == ["evt-1"]
