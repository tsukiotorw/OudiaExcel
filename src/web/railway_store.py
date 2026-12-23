from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from threading import RLock
from time import monotonic
from typing import Callable

from uuid import uuid4

from src.models.railway import Railway

RAILWAY_TTL = 60 * 60
MAX_RAILWAYS = 50
MAX_RAILWAYS_PER_SESSION = 5
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@dataclass(slots=True)
class _RailwayEntry:
    railway: Railway
    file_key: str
    session_id: str
    last_used: float
    settings: dict = field(default_factory=dict)


# このインメモリストアは単一ワーカーでの運用を前提とする。
class RailwayStore:
    """単一ワーカー運用を前提としたスレッドセーフなRailway一時ストア。"""

    def __init__(
        self,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._clock = clock or monotonic
        self._entries: dict[str, _RailwayEntry] = {}
        self._lock = RLock()

    def register(
        self,
        railway: Railway,
        file_key: str,
        session_id: str,
    ) -> str:
        with self._lock:
            now = self._clock()
            self._cleanup(now)

            for railway_id, entry in self._entries.items():
                if (
                    entry.session_id == session_id
                    and entry.file_key == file_key
                ):
                    entry.last_used = now
                    return railway_id

            session_entries = [
                (railway_id, entry)
                for railway_id, entry in self._entries.items()
                if entry.session_id == session_id
            ]
            while len(session_entries) >= MAX_RAILWAYS_PER_SESSION:
                self._remove_oldest(session_entries)
                session_entries = [
                    (railway_id, entry)
                    for railway_id, entry in self._entries.items()
                    if entry.session_id == session_id
                ]

            while len(self._entries) >= MAX_RAILWAYS:
                self._remove_oldest(list(self._entries.items()))

            railway_id = uuid4().hex
            self._entries[railway_id] = _RailwayEntry(
                railway=railway,
                file_key=file_key,
                session_id=session_id,
                last_used=now,
            )
            return railway_id

    def get(
        self,
        railway_id: str,
        session_id: str,
    ) -> tuple[Railway, str] | None:
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            entry = self._entries.get(railway_id)
            if entry is None or entry.session_id != session_id:
                return None

            entry.last_used = now
            return entry.railway, entry.file_key

    def get_settings(
        self,
        railway_id: str,
        session_id: str,
    ) -> dict | None:
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            entry = self._entries.get(railway_id)
            if entry is None or entry.session_id != session_id:
                return None

            entry.last_used = now
            return deepcopy(entry.settings)

    def save_settings(
        self,
        railway_id: str,
        session_id: str,
        station_aliases: dict[str, str],
        station_no_mark: dict[str, bool],
        train_type_colors: dict[int, str] | None = None,
        train_type_fills: dict[int, str] | None = None,
        legend_settings: dict[str, bool] | None = None,
        display_settings: dict | None = None,
    ) -> bool:
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            entry = self._entries.get(railway_id)
            if entry is None or entry.session_id != session_id:
                return False

            settings = deepcopy(entry.settings)
            settings["station_aliases"] = station_aliases
            settings["station_no_mark"] = station_no_mark

            if train_type_colors is not None:
                settings["train_type_colors"] = {
                    str(index): color
                    for index, color in train_type_colors.items()
                }
            if train_type_fills is not None:
                settings["train_type_fills"] = {
                    str(index): color
                    for index, color in train_type_fills.items()
                }
            if legend_settings is not None:
                settings["legend_settings"] = legend_settings
            if display_settings is not None:
                settings["display_settings"] = display_settings

            entry.settings = deepcopy(settings)
            entry.last_used = now
            return True

    def cleanup(self) -> None:
        with self._lock:
            self._cleanup(self._clock())

    def _cleanup(self, now: float) -> None:
        expired_ids = [
            railway_id
            for railway_id, entry in self._entries.items()
            if now - entry.last_used >= RAILWAY_TTL
        ]
        for railway_id in expired_ids:
            del self._entries[railway_id]

    def _remove_oldest(
        self,
        entries: list[tuple[str, _RailwayEntry]],
    ) -> None:
        railway_id, _ = min(entries, key=lambda item: item[1].last_used)
        del self._entries[railway_id]
