from datetime import UTC, datetime

import pytest

from app.security import is_valid_signature, sign

SECRET = "test-secret"
BODY = b'{"event_id": "evt-1"}'
NOW = datetime(2026, 1, 1, tzinfo=UTC)
TIMESTAMP = str(int(NOW.timestamp()))


def check(
    timestamp: str = TIMESTAMP, body: bytes = BODY, signature: str = sign(SECRET, TIMESTAMP, BODY)
) -> bool:
    return is_valid_signature(SECRET, timestamp, body, signature, NOW, tolerance_seconds=300)


def test_valid_signature() -> None:
    assert check()


def test_known_value() -> None:
    # Calculated with: printf '1700000000.{}' | openssl dgst -sha256 -hmac test-secret
    assert (
        sign(SECRET, "1700000000", b"{}")
        == "sha256=87d3ed18b9b403e7da0fc3a3ae8b9394303805a049ea06f87c2ef4380b521fa9"
    )


@pytest.mark.parametrize(
    "signature",
    ["", "sha256=", sign("other-secret", TIMESTAMP, BODY), "sha256=\u00e9"],
    ids=["missing", "empty", "other secret", "not ascii"],
)
def test_wrong_signature(signature: str) -> None:
    assert not check(signature=signature)


def test_changed_body() -> None:
    assert not check(body=BODY + b" ")


def test_changed_timestamp() -> None:
    assert not check(timestamp=str(int(TIMESTAMP) + 1))


@pytest.mark.parametrize(
    ("offset", "valid"), [(-301, False), (-300, True), (300, True), (301, False)]
)
def test_age_limit(offset: int, valid: bool) -> None:
    timestamp = str(int(TIMESTAMP) + offset)
    assert check(timestamp=timestamp, signature=sign(SECRET, timestamp, BODY)) is valid


def test_timestamp_that_is_not_a_number() -> None:
    assert not check(timestamp="soon", signature=sign(SECRET, "soon", BODY))
