"""The demo receiver must report each event as processed once, also when repeats come together."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from threading import Barrier, BrokenBarrierError

import pytest

from demo import receiver


class SlowSet(set[str]):
    """Holds every lookup until a second one arrives, or for a moment if none can."""

    def __init__(self) -> None:
        super().__init__()
        self.both_looked = Barrier(2, timeout=0.5)

    def __contains__(self, key: object) -> bool:
        found = super().__contains__(key)
        with suppress(BrokenBarrierError):
            self.both_looked.wait()
        return found


def test_parallel_repeats_are_processed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(receiver, "seen_keys", SlowSet())
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(receiver.receive, ["evt-1", "evt-1"]))

    assert sorted(answer["result"] for answer in answers) == ["processed", "repeated"]
