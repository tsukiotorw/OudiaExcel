from concurrent.futures import ThreadPoolExecutor

from src.models.railway import Railway
from src.web.railway_store import (
    MAX_RAILWAYS,
    MAX_RAILWAYS_PER_SESSION,
    RAILWAY_TTL,
    RailwayStore,
)


class MutableClock:
    def __init__(self) -> None:
        self.current = 0.0

    def __call__(self) -> float:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current += seconds


def _railway(name: str = "Test Railway") -> Railway:
    return Railway(name=name)


def test_register_and_get_railway() -> None:
    store = RailwayStore()
    railway = _railway()

    railway_id = store.register(railway, "file-key", "session-a")

    assert store.get(railway_id, "session-a") == (railway, "file-key")


def test_get_rejects_railway_after_idle_expiration() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_id = store.register(_railway(), "file-key", "session-a")

    clock.advance(RAILWAY_TTL)

    assert store.get(railway_id, "session-a") is None


def test_get_updates_last_used_time_and_extends_expiration() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_id = store.register(_railway(), "file-key", "session-a")

    clock.advance(RAILWAY_TTL - 60)
    assert store.get(railway_id, "session-a") is not None
    clock.advance(RAILWAY_TTL - 60)
    assert store.get(railway_id, "session-a") is not None


def test_global_limit_evicts_oldest_railway() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_ids = []

    for index in range(MAX_RAILWAYS):
        railway_ids.append(
            store.register(_railway(str(index)), str(index), f"session-{index}")
        )
        clock.advance(1)

    newest_id = store.register(
        _railway("newest"),
        "newest",
        "new-session",
    )

    assert store.get(railway_ids[0], "session-0") is None
    assert store.get(railway_ids[-1], f"session-{MAX_RAILWAYS - 1}") is not None
    assert store.get(newest_id, "new-session") is not None


def test_session_limit_evicts_oldest_railway_for_that_session() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_ids = []

    for index in range(MAX_RAILWAYS_PER_SESSION):
        railway_ids.append(
            store.register(_railway(str(index)), str(index), "session-a")
        )
        clock.advance(1)

    newest_id = store.register(_railway("newest"), "newest", "session-a")

    assert store.get(railway_ids[0], "session-a") is None
    assert store.get(railway_ids[-1], "session-a") is not None
    assert store.get(newest_id, "session-a") is not None


def test_lru_eviction_preserves_recently_used_railway() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_ids = []

    for index in range(MAX_RAILWAYS_PER_SESSION):
        railway_ids.append(
            store.register(_railway(str(index)), str(index), "session-a")
        )
        clock.advance(1)

    assert store.get(railway_ids[0], "session-a") is not None
    newest_id = store.register(_railway("newest"), "newest", "session-a")

    assert store.get(railway_ids[0], "session-a") is not None
    assert store.get(railway_ids[1], "session-a") is None
    assert store.get(newest_id, "session-a") is not None


def test_get_hides_missing_and_other_session_ids() -> None:
    store = RailwayStore()
    railway_id = store.register(_railway(), "file-key", "session-a")

    assert store.get(railway_id, "session-b") is None
    assert store.get("missing-id", "session-a") is None


def test_cleanup_removes_expired_railways() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_id = store.register(_railway(), "file-key", "session-a")

    clock.advance(RAILWAY_TTL)
    store.cleanup()

    assert not store._entries
    assert store.get(railway_id, "session-a") is None


def test_concurrent_register_get_and_cleanup_keep_limits_consistent() -> None:
    store = RailwayStore()

    def register_many(worker_index: int) -> list[tuple[str, str]]:
        session_id = f"session-{worker_index}"
        ids = [
            store.register(
                _railway(f"{worker_index}-{item_index}"),
                f"file-{worker_index}-{item_index}",
                session_id,
            )
            for item_index in range(20)
        ]
        for railway_id in ids:
            store.get(railway_id, session_id)
        store.cleanup()
        return [(railway_id, session_id) for railway_id in ids]

    with ThreadPoolExecutor(max_workers=8) as executor:
        registered = [
            item
            for result in executor.map(register_many, range(8))
            for item in result
        ]

    assert len(store._entries) <= MAX_RAILWAYS
    for session_id in {owner for _, owner in registered}:
        assert sum(
            entry.session_id == session_id
            for entry in store._entries.values()
        ) <= MAX_RAILWAYS_PER_SESSION

    for railway_id, session_id in registered:
        result = store.get(railway_id, session_id)
        if result is not None:
            assert result[0].name.startswith(session_id.removeprefix("session-"))
