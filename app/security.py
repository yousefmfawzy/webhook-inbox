"""HMAC-SHA256 signature over "<timestamp>.<raw body>"."""

import hashlib
import hmac
from datetime import datetime


def sign(secret: str, timestamp: str, body: bytes) -> str:
    message = timestamp.encode() + b"." + body
    return "sha256=" + hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def is_valid_signature(
    secret: str,
    timestamp: str,
    body: bytes,
    signature: str,
    now: datetime,
    tolerance_seconds: int,
) -> bool:
    # Compared as bytes: compare_digest raises an error for text that is not ASCII.
    if not hmac.compare_digest(sign(secret, timestamp, body).encode(), signature.encode()):
        return False
    # The timestamp is part of the signed message, so an old request cannot be given a new one.
    try:
        age = int(now.timestamp()) - int(timestamp)
    except ValueError:
        return False
    return abs(age) <= tolerance_seconds
