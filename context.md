## .\src\web\railway_store.py
```py
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import RLock
from typing import Callable
from uuid import uuid4

from src.models.railway import Railway

RAILWAY_TTL = timedelta(minutes=60)
MAX_RAILWAYS = 50
MAX_RAILWAYS_PER_SESSION = 5
MAX_UPLOAD_BYTES = 10 * 1024 * 1024


@dataclass(slots=True)
class _RailwayEntry:
    railway: Railway
    file_key: str
    session_id: str
    last_used: datetime


# このインメモリストアは単一ワーカーでの運用を前提とする。
class RailwayStore:
    """単一ワーカー運用を前提としたスレッドセーフなRailway一時ストア。"""

    def __init__(
        self,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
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

    def cleanup(self) -> None:
        with self._lock:
            self._cleanup(self._clock())

    def _cleanup(self, now: datetime) -> None:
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

```

## .\src\web\routes.py
```py

import hashlib
import re
import secrets
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask

from src.application.excel_export import export_station_timetable
from src.application.oud2_loader import load_oud2
from src.application.station_timetable import generate_station_timetable
from src.models.railway import Railway
from src.models.station import Station
from src.models.timetable import StationTimetable, TimetableEntry
from src.timetable.display_config import (
    BorderConfig,
    BorderSideConfig,
    TimetableDisplayConfig,
)
from src.timetable.display_layout import (
    EntryLayout,
    get_entry_layout,
    merge_timetable_hours,
)
from src.web.railway_store import MAX_UPLOAD_BYTES, RailwayStore
from src.web.settings import (
    load_station_settings,
    save_station_settings,
)

WEB_DIR = Path(__file__).resolve().parent

router = APIRouter()
templates = Jinja2Templates(directory=WEB_DIR / "templates")

railway_store = RailwayStore()
_EXPIRED_RAILWAY_ERROR = (
    "ファイルの有効期限が切れました。もう一度アップロードしてください"
)
_UPLOAD_TOO_LARGE_ERROR = "アップロードできるファイルサイズは10MiBまでです。"


class _UploadTooLargeError(Exception):
    pass


_BORDER_SIDES = ("top", "bottom", "left", "right")
_BORDER_STYLES = {
    "thin",
    "medium",
    "thick",
    "dashed",
    "dotted",
    "double",
}
_TRAIN_MIDDLE_ROW_HEIGHT = 18.0
_ENTRY_FONT_MODE_CHOICES = {
    "destination": ("independent", "train_type"),
    "train_type": ("independent", "destination"),
    "minute": ("independent", "destination", "train_type"),
}
_ACTIVE_TAB_IDS = (
    "stations",
    "title",
    "header",
    "hour",
    "train",
    "legend",
)


def _build_timetable_layout(
    timetable: StationTimetable,
    config: TimetableDisplayConfig,
) -> dict[str, list[dict]]:
    """Build per-entry display rows and shared per-hour row dimensions."""
    def entry_font_style(
        kind: str,
        train_type_index: int,
    ) -> dict[str, str | int]:
        font_name, font_size, font_color = (
            config.get_entry_font_settings(kind, train_type_index)
        )
        return {
            "font_name": font_name,
            "font_size": font_size,
            "font_color": font_color,
        }

    direction_hours = {
        "down": timetable.down,
        "up": timetable.up,
    }
    layouts_by_direction: dict[
        str,
        dict[int, list[tuple[TimetableEntry, EntryLayout]]],
    ] = {
        direction: {
            hour.hour: [
                (entry, get_entry_layout(entry, config))
                for entry in hour.entries
            ]
            for hour in hours
        }
        for direction, hours in direction_hours.items()
    }

    row_counts: dict[int, int] = {}
    for slot in merge_timetable_hours(timetable.down, timetable.up):
        entry_layouts = (
            *layouts_by_direction["down"].get(slot.hour, []),
            *layouts_by_direction["up"].get(slot.hour, []),
        )
        if entry_layouts:
            row_count = max(len(layout) for _, layout in entry_layouts)
        elif (
            config.destination_position == "bottom"
            or config.train_type_position == "bottom"
        ):
            row_count = 3
        else:
            row_count = 2
        row_counts[slot.hour] = row_count

    result: dict[str, list[dict]] = {}
    for direction, hours in direction_hours.items():
        direction_data = []
        for hour in hours:
            row_count = row_counts[hour.hour]
            if row_count == 2:
                row_heights = [
                    config.train_upper_row_height,
                    config.train_lower_row_height,
                ]
            else:
                row_heights = [
                    config.train_upper_row_height,
                    _TRAIN_MIDDLE_ROW_HEIGHT,
                    config.train_lower_row_height,
                ]

            entries_data = []
            for entry, layout in layouts_by_direction[direction][hour.hour]:
                rows = [
                    [
                        {
                            "kind": kind,
                            "value": _timetable_entry_item_value(
                                entry,
                                kind,
                                config,
                            ),
                            **entry_font_style(kind, entry.train_type.index),
                            **(
                                {
                                    "full_name": entry.train_type.name,
                                    "short_name": entry.train_type.short_name,
                                }
                                if kind == "train_type"
                                else {}
                            ),
                        }
                        for kind in row
                    ]
                    for row in layout
                ]
                entries_data.append(
                    {
                        "train_number": entry.train_number,
                        "train_type_index": entry.train_type.index,
                        "rows": rows,
                    }
                )

            direction_data.append(
                {
                    "hour": hour.hour,
                    "row_count": row_count,
                    "row_heights": row_heights,
                    "entries": entries_data,
                }
            )
        result[direction] = direction_data
    return result


def _build_center_timetable_layout(
    timetable: StationTimetable,
    timetable_layout: dict[str, list[dict]],
) -> list[dict]:
    """Combine the direction layouts in the timetable's shared hour order."""
    layouts_by_direction = {
        direction: {hour["hour"]: hour for hour in hours}
        for direction, hours in timetable_layout.items()
    }
    center_hours = []
    for slot in merge_timetable_hours(timetable.down, timetable.up):
        up_hour = layouts_by_direction["up"].get(slot.hour)
        down_hour = layouts_by_direction["down"].get(slot.hour)
        source = up_hour or down_hour
        if source is None:
            continue
        center_hours.append(
            {
                "hour": slot.hour,
                "row_count": source["row_count"],
                "row_heights": source["row_heights"],
                "up": up_hour,
                "down": down_hour,
            }
        )
    return center_hours


def _timetable_entry_item_value(
    entry: TimetableEntry,
    kind: str,
    config: TimetableDisplayConfig,
) -> str | int:
    if kind == "destination":
        return entry.destination.display_name
    if kind == "train_type":
        return (
            entry.train_type.short_name
            if config.use_train_type_short_name and entry.train_type.short_name
            else entry.train_type.name
        )
    if kind == "minute":
        return entry.minute
    raise ValueError(f"Unsupported timetable entry item: {kind}")


def _get_session_id(request: Request) -> tuple[str, bool]:
    """CookieからセッションIDを取得し、なければ新規発行する。"""
    session_id = request.cookies.get("session_id")

    if session_id:
        return session_id, False

    return secrets.token_urlsafe(32), True


def _set_session_cookie(
    response: Response,
    session_id: str,
    is_new_session: bool,
) -> Response:
    """新規セッションの場合にCookieを設定する。"""
    if is_new_session:
        response.set_cookie(
            key="session_id",
            value=session_id,
            httponly=True,
            samesite="lax",
            secure=False,
            max_age=60 * 60 * 24 * 30,
        )

    return response


def _apply_station_settings(
    railway: Railway,
    settings: dict,
) -> Railway:
    """保存済みの駅設定を、元データを変更せず新しい路線データへ反映する。"""
    aliases = settings.get("station_aliases", {})
    no_mark = settings.get("station_no_mark", {})

    if not isinstance(aliases, dict):
        aliases = {}

    if not isinstance(no_mark, dict):
        no_mark = {}

    copied_stations: dict[int, Station] = {}

    def copy_station(station: Station) -> Station:
        key = id(station)
        if key not in copied_stations:
            copied_stations[key] = replace(
                station,
                short_name=aliases.get(station.name, ""),
                is_no_mark=no_mark.get(station.name, False),
            )
        return copied_stations[key]

    stations = [copy_station(station) for station in railway.stations]
    diagrams = [
        replace(
            diagram,
            trains=[
                replace(
                    train,
                    stop_times=[
                        replace(
                            stop_time,
                            station=copy_station(stop_time.station),
                        )
                        for stop_time in train.stop_times
                    ],
                )
                for train in diagram.trains
            ],
        )
        for diagram in railway.diagrams
    ]

    return replace(railway, stations=stations, diagrams=diagrams)


def _validated_color(value: object, default: str) -> str:
    color = str(value or "")
    return color.upper() if re.fullmatch(r"[0-9A-Fa-f]{6}", color) else default


def _optional_font_name(value: object) -> str | None:
    if value is None:
        return None
    name = str(value).strip()
    return name[:100] or None


def _optional_font_size(value: object) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        size = int(value)
    except (TypeError, ValueError):
        return None
    return size if 6 <= size <= 72 else None


def _optional_color(value: object) -> str | None:
    color = str(value or "").strip().lstrip("#")
    return color.upper() if re.fullmatch(r"[0-9A-Fa-f]{6}", color) else None


def _submitted_optional(
    form_data,
    saved: dict,
    key: str,
    parser,
) -> str | int | None:
    if key not in form_data:
        return parser(saved.get(key))

    submitted = form_data.get(key)
    if submitted is None or str(submitted).strip() == "":
        return None

    parsed = parser(submitted)
    return parsed if parsed is not None else parser(saved.get(key))


def _valid_choice(value: object, choices: tuple[str, ...]) -> str | None:
    if isinstance(value, str) and value in choices:
        return value
    return None


def _normalize_active_tab(value: object) -> str:
    if isinstance(value, str) and value in _ACTIVE_TAB_IDS:
        return value
    return "stations"


def _valid_train_row_height(value: object) -> float | None:
    try:
        height = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None

    if (
        not height.is_finite()
        or not Decimal("1") <= height <= Decimal("100")
    ):
        return None
    if height * 2 != (height * 2).to_integral_value():
        return None
    return float(height)


def _valid_train_column_width(value: object) -> float | None:
    try:
        width = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None

    if not width.is_finite() or not Decimal("1") <= width <= Decimal("50"):
        return None
    if width * 2 != (width * 2).to_integral_value():
        return None
    return float(width)


def _load_style_settings(
    display_settings: dict,
    key: str,
    defaults: dict,
) -> dict:
    saved = display_settings.get(key, {})
    if not isinstance(saved, dict):
        saved = {}

    style = defaults.copy()
    style.update(saved)
    style["font_name"] = str(style.get("font_name", ""))[:100] or defaults["font_name"]

    try:
        font_size = int(style["font_size"])
    except (TypeError, ValueError):
        font_size = defaults["font_size"]
    style["font_size"] = font_size if 6 <= font_size <= 72 else defaults["font_size"]
    style["font_color"] = _validated_color(
        style.get("font_color"),
        defaults["font_color"],
    )

    if key == "header":
        for direction in ("up", "down"):
            field_name = f"{direction}_header_text"
            text = style.get(field_name)
            style[field_name] = (
                text if isinstance(text, str) else defaults[field_name]
            )

    fill = style.get("fill")
    style["fill"] = (
        str(fill).upper()
        if isinstance(fill, str) and re.fullmatch(r"[0-9A-Fa-f]{6}", fill)
        else None
    )
    if key == "header":
        for direction in ("up", "down"):
            direction_fill = style.get(f"{direction}_fill")
            style[f"{direction}_fill"] = (
                direction_fill.upper()
                if isinstance(direction_fill, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", direction_fill)
                else None
            )
    return style


def _read_style_settings(
    form_data,
    saved: dict,
    defaults: dict,
    prefix: str,
) -> dict:
    font_name = str(form_data.get(f"{prefix}_font_name", "")).strip()
    try:
        font_size = int(form_data.get(f"{prefix}_font_size", defaults["font_size"]))
    except (TypeError, ValueError):
        font_size = saved.get("font_size", defaults["font_size"])
    if not 6 <= font_size <= 72:
        font_size = saved.get("font_size", defaults["font_size"])

    submitted_color = str(form_data.get(f"{prefix}_font_color", "")).strip()
    font_color = (
        submitted_color[1:].upper()
        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_color)
        else saved.get("font_color", defaults["font_color"])
    )

    fill = None
    if form_data.get(f"{prefix}_fill_enabled") == "true":
        submitted_fill = str(form_data.get(f"{prefix}_fill", "")).strip()
        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_fill):
            fill = submitted_fill[1:].upper()
        else:
            fill = saved.get("fill")

    style = {
        "font_name": font_name[:100] if font_name else saved.get(
            "font_name", defaults["font_name"]
        ),
        "font_size": font_size,
        "font_color": font_color,
        "fill": fill,
    }
    if prefix == "header":
        for direction in ("up", "down"):
            text_field = f"{direction}_header_text"
            if text_field in form_data:
                style[text_field] = str(form_data.get(text_field, ""))
            else:
                saved_text = saved.get(
                    text_field,
                    defaults[text_field],
                )
                style[text_field] = (
                    saved_text
                    if isinstance(saved_text, str)
                    else defaults[text_field]
                )

            direction_fill = None
            if form_data.get(f"{direction}_header_fill_enabled") == "true":
                submitted_fill = str(
                    form_data.get(f"{direction}_header_fill", "")
                ).strip()
                if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_fill):
                    direction_fill = submitted_fill[1:].upper()
                else:
                    direction_fill = saved.get(f"{direction}_fill")
            style[f"{direction}_fill"] = direction_fill
    return style


def _border_config_from_settings(settings: object) -> BorderConfig:
    border = BorderConfig()
    if not isinstance(settings, dict):
        return border

    for side in _BORDER_SIDES:
        values = settings.get(side, {})
        if not isinstance(values, dict):
            continue
        enabled = values.get("enabled", False)
        style = values.get("style", "thin")
        setattr(
            border,
            side,
            BorderSideConfig(
                enabled=enabled if isinstance(enabled, bool) else False,
                color=_validated_color(values.get("color"), "000000"),
                style=style if style in _BORDER_STYLES else "thin",
            ),
        )
    return border


def _display_config_from_settings(
    settings: dict,
) -> TimetableDisplayConfig:
    display_settings = settings.get("display_settings", {})
    if not isinstance(display_settings, dict):
        display_settings = {}

    config = TimetableDisplayConfig()
    title = _load_style_settings(
        display_settings,
        "title",
        {
            "font_name": config.title_font_name,
            "font_size": config.title_font_size,
            "font_color": config.title_font_color,
            "fill": config.title_fill,
        },
    )
    saved_title = display_settings.get("title", {})
    if not isinstance(saved_title, dict):
        saved_title = {}
    title_borders = saved_title.get("borders", {})
    config.title_font_name = title["font_name"]
    config.title_font_size = title["font_size"]
    config.title_font_color = title["font_color"]
    config.title_fill = title["fill"]
    config.title_border = _border_config_from_settings(
        title_borders
    )

    header = _load_style_settings(
        display_settings,
        "header",
        {
            "font_name": config.header_font_name,
            "font_size": config.header_font_size,
            "font_color": config.header_font_color,
            "fill": config.header_fill,
            "up_header_text": config.up_header_text,
            "down_header_text": config.down_header_text,
        },
    )
    config.header_font_name = header["font_name"]
    config.header_font_size = header["font_size"]
    config.header_font_color = header["font_color"]
    config.up_header_text = header["up_header_text"]
    config.down_header_text = header["down_header_text"]
    config.header_fill = header["fill"]
    config.up_header_fill = header["up_fill"]
    config.down_header_fill = header["down_fill"]
    config.header_border = _border_config_from_settings(
        display_settings.get("header_border")
    )

    hour = _load_style_settings(
        display_settings,
        "hour",
        {
            "font_name": config.hour_font_name,
            "font_size": config.hour_font_size,
            "font_color": config.hour_font_color,
            "fill": config.hour_fill,
        },
    )
    config.hour_font_name = hour["font_name"]
    config.hour_font_size = hour["font_size"]
    config.hour_font_color = hour["font_color"]
    config.hour_fill = hour["fill"]
    config.hour_border = _border_config_from_settings(
        display_settings.get("hour_border")
    )
    hour_column_mode = display_settings.get("hour_column_mode")
    config.hour_column_mode = (
        hour_column_mode
        if isinstance(hour_column_mode, str)
        and hour_column_mode in {"separate", "center"}
        else config.hour_column_mode
    )

    timetable_settings = display_settings.get("timetable", {})
    if not isinstance(timetable_settings, dict):
        timetable_settings = {}
    config.up_timetable_fill = _validated_color(
        timetable_settings.get("up_fill"),
        config.up_timetable_fill,
    )
    config.up_timetable_alt_fill = _validated_color(
        timetable_settings.get("up_alt_fill"),
        config.up_timetable_alt_fill,
    )
    config.down_timetable_fill = _validated_color(
        timetable_settings.get("down_fill"),
        config.down_timetable_fill,
    )
    config.down_timetable_alt_fill = _validated_color(
        timetable_settings.get("down_alt_fill"),
        config.down_timetable_alt_fill,
    )

    train_settings = display_settings.get("train", {})
    if not isinstance(train_settings, dict):
        train_settings = {}
    config.train_column_width = (
        _valid_train_column_width(train_settings.get("train_column_width"))
        or config.train_column_width
    )
    config.destination_position = (
        _valid_choice(
            train_settings.get("destination_position"),
            ("top", "bottom"),
        )
        or config.destination_position
    )
    config.train_type_position = (
        _valid_choice(
            train_settings.get("train_type_position"),
            ("top", "bottom"),
        )
        or config.train_type_position
    )
    config.metadata_order = (
        _valid_choice(
            train_settings.get("metadata_order"),
            ("destination_first", "train_type_first"),
        )
        or config.metadata_order
    )
    config.train_upper_row_height = (
        _valid_train_row_height(
            train_settings.get("train_upper_row_height")
        )
        or config.train_upper_row_height
    )
    config.train_lower_row_height = (
        _valid_train_row_height(
            train_settings.get("train_lower_row_height")
        )
        or config.train_lower_row_height
    )
    train_defaults = {
        "metadata_font_name": config.metadata_font_name,
        "metadata_font_size": config.metadata_font_size,
        "minute_font_name": config.minute_font_name,
        "minute_font_size": config.minute_font_size,
    }
    train_settings = {**train_defaults, **train_settings}
    for key in ("metadata_font_size", "minute_font_size"):
        try:
            size = int(train_settings[key])
        except (TypeError, ValueError):
            size = train_defaults[key]
        train_settings[key] = size if 6 <= size <= 72 else train_defaults[key]
    config.metadata_font_name = str(
        train_settings.get("metadata_font_name", config.metadata_font_name)
    )[:100]
    config.metadata_font_size = train_settings.get(
        "metadata_font_size",
        config.metadata_font_size,
    )
    config.minute_font_name = str(
        train_settings.get("minute_font_name", config.minute_font_name)
    )[:100]
    config.minute_font_size = train_settings.get(
        "minute_font_size",
        config.minute_font_size,
    )
    for item in ("destination", "train_type"):
        setattr(
            config,
            f"{item}_font_name",
            _optional_font_name(
                train_settings.get(f"{item}_font_name")
            ),
        )
        setattr(
            config,
            f"{item}_font_size",
            _optional_font_size(
                train_settings.get(f"{item}_font_size")
            ),
        )
        setattr(
            config,
            f"{item}_font_color",
            _optional_color(
                train_settings.get(f"{item}_font_color")
            ),
        )
    for item, choices in _ENTRY_FONT_MODE_CHOICES.items():
        mode = train_settings.get(f"{item}_font_mode")
        setattr(
            config,
            f"{item}_font_mode",
            mode if mode in choices else "independent",
        )
    config.train_font_color = _validated_color(
        train_settings.get("train_font_color"),
        config.train_font_color,
    )

    train_fill_enabled = train_settings.get("train_fill_enabled")

    # 新設定がない場合は旧設定から有効・無効を判定する
    if not isinstance(train_fill_enabled, bool):
        legacy_fill = str(train_settings.get("train_fill", ""))
        train_fill_enabled = (
            bool(re.fullmatch(r"[0-9A-Fa-f]{6}", legacy_fill))
            and legacy_fill.upper() != "FAFAFA"
        )

    saved_train_fill = str(train_settings.get("train_fill") or "")
    config.train_fill = (
        saved_train_fill.upper()
        if (
            train_fill_enabled
            and re.fullmatch(r"[0-9A-Fa-f]{6}", saved_train_fill)
        )
        else None
    )

    config.show_destination = (
        train_settings.get("show_destination")
        if isinstance(train_settings.get("show_destination"), bool)
        else config.show_destination
    )
    config.use_train_type_short_name = (
        train_settings.get("use_train_type_short_name")
        if isinstance(train_settings.get("use_train_type_short_name"), bool)
        else config.use_train_type_short_name
    )
    saved_column_visibility = display_settings.get(
        "train_type_column_visible", {}
    )
    if not isinstance(saved_column_visibility, dict):
        saved_column_visibility = {}
    config.train_type_column_visible = {
        int(index): visible
        for index, visible in saved_column_visibility.items()
        if str(index).isdigit() and isinstance(visible, bool)
    }
    config.train_border = _border_config_from_settings(
        display_settings.get("train_border")
    )

    train_minute_border = display_settings.get("train_minute_border", {})
    if isinstance(train_minute_border, dict):
        config.train_separator = BorderSideConfig(
            enabled=(
                train_minute_border.get("enabled")
                if isinstance(train_minute_border.get("enabled"), bool)
                else False
            ),
            color=_validated_color(
                train_minute_border.get("color"),
                "000000",
            ),
            style=(
                train_minute_border.get("style", "thin")
                if train_minute_border.get("style") in _BORDER_STYLES
                else "thin"
            ),
        )

    legend_defaults = {
        "label_font_name": config.legend_label_font_name,
        "label_font_size": config.legend_label_font_size,
        "label_font_color": config.legend_label_font_color,
        "label_fill": config.legend_label_fill,
        "font_name": config.legend_font_name,
        "font_size": config.legend_font_size,
        "fill": config.legend_fill,
        "font_color": config.legend_font_color,
        "row_height": config.legend_row_height,
        "show_destination_legend": config.show_destination_legend,
    }
    saved_legend = display_settings.get("legend", {})
    if not isinstance(saved_legend, dict):
        saved_legend = {}
    legend = legend_defaults.copy()
    legend.update(saved_legend)
    config.legend_label_font_name = str(legend["label_font_name"])[:100]
    config.legend_label_font_size = _valid_font_size(
        legend.get("label_font_size"),
        legend_defaults["label_font_size"],
    )
    config.legend_label_font_color = _validated_color(
        legend.get("label_font_color"),
        legend_defaults["label_font_color"],
    )
    config.legend_label_fill = _validated_color(
        legend.get("label_fill"),
        legend_defaults["label_fill"],
    )
    config.legend_font_name = str(legend["font_name"])[:100]
    config.legend_font_size = _valid_font_size(
        legend.get("font_size"),
        legend_defaults["font_size"],
    )
    config.legend_fill = _validated_color(
        legend.get("fill"),
        legend_defaults["fill"],
    )
    config.legend_font_color = _validated_color(
        legend.get("font_color"),
        legend_defaults["font_color"],
    )

    minute_color_mode = train_settings.get(
        "minute_color_mode",
        config.minute_color_mode,
    )

    if minute_color_mode not in ("legend", "custom"):
        minute_color_mode = config.minute_color_mode

    config.minute_color_mode = minute_color_mode
    config.minute_font_color = _optional_color(
        train_settings.get("minute_font_color")
    )

    try:
        row_height = float(legend["row_height"])
    except (TypeError, ValueError):
        row_height = legend_defaults["row_height"]
    config.legend_row_height = (
        row_height if 10 <= row_height <= 100 else legend_defaults["row_height"]
    )
    config.show_destination_legend = (
        legend["show_destination_legend"]
        if isinstance(legend["show_destination_legend"], bool)
        else config.show_destination_legend
    )
    config.show_legend = (
        display_settings.get("show_legend")
        if isinstance(display_settings.get("show_legend"), bool)
        else config.show_legend
    )
    config.show_train_type_legend = (
        display_settings.get("show_train_type_legend")
        if isinstance(display_settings.get("show_train_type_legend"), bool)
        else config.show_train_type_legend
    )
    config.show_up_destination_legend = (
        legend.get("show_up_destination_legend")
        if isinstance(legend.get("show_up_destination_legend"), bool)
        else config.show_destination_legend
    )
    config.show_down_destination_legend = (
        legend.get("show_down_destination_legend")
        if isinstance(legend.get("show_down_destination_legend"), bool)
        else config.show_destination_legend
    )
    config.legend_border = _border_config_from_settings(
        display_settings.get("legend_border")
    )
    saved_colors = settings.get("train_type_colors", {})
    if not isinstance(saved_colors, dict):
        saved_colors = {}
    config.train_type_colors = {
        int(index): color.upper()
        for index, color in saved_colors.items()
        if str(index).isdigit()
        and isinstance(color, str)
        and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
    }
    saved_type_visibility = display_settings.get(
        "train_type_legend_visible", {}
    )
    if not isinstance(saved_type_visibility, dict):
        saved_type_visibility = {}
    config.train_type_visible = {
        int(index): visible
        for index, visible in saved_type_visibility.items()
        if str(index).isdigit() and isinstance(visible, bool)
    }
    saved_type_fills = display_settings.get(
        "train_type_fills",
        settings.get("train_type_fills", {}),
    )
    if not isinstance(saved_type_fills, dict):
        saved_type_fills = {}
    config.train_type_fills = {
        int(index): color.upper()
        for index, color in saved_type_fills.items()
        if str(index).isdigit()
        and isinstance(color, str)
        and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
    }
    saved_highlight_enabled = display_settings.get(
        "train_type_minute_highlight_enabled", {}
    )
    if isinstance(saved_highlight_enabled, dict):
        config.train_type_minute_highlight_enabled = {
            int(index): enabled
            for index, enabled in saved_highlight_enabled.items()
            if str(index).isdigit() and isinstance(enabled, bool)
        }
    saved_highlight_fills = display_settings.get(
        "train_type_minute_highlight_fills", {}
    )
    if isinstance(saved_highlight_fills, dict):
        config.train_type_minute_highlight_fills = {
            int(index): color.upper()
            for index, color in saved_highlight_fills.items()
            if str(index).isdigit()
            and isinstance(color, str)
            and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
        }
    return config


def _valid_font_size(value: object, default: int) -> int:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return default
    return size if 6 <= size <= 72 else default


def _render_page(
    request: Request,
    session_id: str,
    railway_id: str | None = None,
    error: str | None = None,
    station_index: int | None = None,
    message: str | None = None,
    active_tab: str = "stations",
):
    active_tab = _normalize_active_tab(active_tab)
    railway = None
    file_key = None
    if railway_id is not None:
        stored_railway = railway_store.get(railway_id, session_id)
        if stored_railway is None:
            error = _EXPIRED_RAILWAY_ERROR
        else:
            railway, file_key = stored_railway

    timetable = None
    settings = {}

    if railway is not None and file_key is not None:
        settings = load_station_settings(session_id, file_key)
        railway = _apply_station_settings(railway, settings)

    legend_settings = settings.get("legend_settings", {})

    if not isinstance(legend_settings, dict):
        legend_settings = {}

    display_settings = settings.get("display_settings", {})
    if not isinstance(display_settings, dict):
        display_settings = {}

    display_config = _display_config_from_settings(settings)
    show_legend = legend_settings.get(
        "show_legend",
        display_config.show_legend,
    )
    show_train_type_legend = legend_settings.get(
        "show_train_type_legend",
        display_config.show_train_type_legend,
    )

    header_display_settings = _load_style_settings(
        display_settings,
        "header",
        {
            "font_name": display_config.header_font_name,
            "font_size": display_config.header_font_size,
            "font_color": display_config.header_font_color,
            "fill": display_config.header_fill,
            "up_header_text": display_config.up_header_text,
            "down_header_text": display_config.down_header_text,
        },
    )
    hour_display_settings = _load_style_settings(
        display_settings,
        "hour",
        {
            "font_name": display_config.hour_font_name,
            "font_size": display_config.hour_font_size,
            "font_color": display_config.hour_font_color,
            "fill": display_config.hour_fill,
        },
    )

    legend_defaults = {
        "label_font_name": display_config.legend_label_font_name,
        "label_font_size": display_config.legend_label_font_size,
        "label_font_color": display_config.legend_label_font_color,
        "label_fill": display_config.legend_label_fill,
        "font_name": display_config.legend_font_name,
        "font_size": display_config.legend_font_size,
        "fill": display_config.legend_fill,
        "font_color": display_config.legend_font_color,
        "row_height": display_config.legend_row_height,
        "show_destination_legend": display_config.show_destination_legend,
    }
    saved_legend_settings = display_settings.get("legend", {})
    if not isinstance(saved_legend_settings, dict):
        saved_legend_settings = {}
    legend_display_settings = legend_defaults.copy()
    legend_display_settings.update(saved_legend_settings)
    for key in ("label_font_size", "font_size"):
        try:
            size = int(legend_display_settings[key])
        except (TypeError, ValueError):
            size = legend_defaults[key]
        legend_display_settings[key] = (
            size if 6 <= size <= 72 else legend_defaults[key]
        )
    for key, default in (
        ("label_font_color", legend_defaults["label_font_color"]),
        ("label_fill", legend_defaults["label_fill"]),
        ("font_color", legend_defaults["font_color"]),
        ("fill", legend_defaults["fill"]),
    ):
        legend_display_settings[key] = _validated_color(
            legend_display_settings.get(key),
            default,
        )
    for key in ("label_font_name", "font_name"):
        legend_display_settings[key] = (
            str(legend_display_settings.get(key, ""))[:100]
            or legend_defaults[key]
        )
    try:
        legend_row_height = float(legend_display_settings["row_height"])
    except (TypeError, ValueError):
        legend_row_height = legend_defaults["row_height"]
    legend_display_settings["row_height"] = (
        legend_row_height
        if 10 <= legend_row_height <= 100
        else legend_defaults["row_height"]
    )
    if not isinstance(legend_display_settings["show_destination_legend"], bool):
        legend_display_settings["show_destination_legend"] = (
            display_config.show_destination_legend
        )

    # 列車欄の表示設定
    train_display_defaults = {
        "metadata_font_name": display_config.metadata_font_name,
        "metadata_font_size": display_config.metadata_font_size,
        "minute_font_name": display_config.minute_font_name,
        "minute_font_size": display_config.minute_font_size,
        "destination_font_name": display_config.destination_font_name,
        "destination_font_size": display_config.destination_font_size,
        "destination_font_color": display_config.destination_font_color,
        "train_type_font_name": display_config.train_type_font_name,
        "train_type_font_size": display_config.train_type_font_size,
        "train_type_font_color": display_config.train_type_font_color,
        "minute_font_color": display_config.minute_font_color,
        "train_font_color": display_config.train_font_color,
        "train_fill": display_config.train_fill,
        "train_fill_enabled": False,
        "minute_color_mode": display_config.minute_color_mode,
        "striped_train_fill": display_config.striped_train_fill,
        "use_train_type_short_name": display_config.use_train_type_short_name,
        "show_destination": display_config.show_destination,
    }

    train_display_settings = {}

    saved_train_display = display_settings.get("train", {})
    if not isinstance(saved_train_display, dict):
        saved_train_display = {}

    train_display_settings.update(train_display_defaults)
    train_display_settings.update(saved_train_display)
    for key in (
        "destination_font_name",
        "train_type_font_name",
    ):
        train_display_settings[key] = _optional_font_name(
            train_display_settings.get(key)
        )
    for key in (
        "destination_font_size",
        "train_type_font_size",
    ):
        train_display_settings[key] = _optional_font_size(
            train_display_settings.get(key)
        )
    for key in (
        "destination_font_color",
        "train_type_font_color",
        "minute_font_color",
    ):
        train_display_settings[key] = _optional_color(
            train_display_settings.get(key)
        )
    for item, choices in _ENTRY_FONT_MODE_CHOICES.items():
        mode_key = f"{item}_font_mode"
        mode = train_display_settings.get(mode_key)
        train_display_settings[mode_key] = (
            mode if mode in choices else "independent"
        )
    train_display_settings.update(
        {
            "train_column_width": display_config.train_column_width,
            "destination_position": display_config.destination_position,
            "train_type_position": display_config.train_type_position,
            "metadata_order": display_config.metadata_order,
            "train_upper_row_height": (
                display_config.train_upper_row_height
            ),
            "train_lower_row_height": (
                display_config.train_lower_row_height
            ),
        }
    )

    # フォントサイズを検証
    for key in ("metadata_font_size", "minute_font_size"):
        try:
            size = int(train_display_settings[key])
        except (TypeError, ValueError):
            size = train_display_defaults[key]

        if not 6 <= size <= 72:
            size = train_display_defaults[key]

        train_display_settings[key] = size

    # 色を検証
    minute_color_mode = train_display_settings.get("minute_color_mode")

    if minute_color_mode not in ("legend", "custom"):
        minute_color_mode = display_config.minute_color_mode

    train_display_settings["minute_color_mode"] = minute_color_mode

    # 列車欄の交互背景色モードを検証
    striped_train_fill = train_display_settings.get(
        "striped_train_fill",
        display_config.striped_train_fill,
    )

    if striped_train_fill not in ("none", "both", "metadata", "minute"):
        striped_train_fill = display_config.striped_train_fill

    train_display_settings["striped_train_fill"] = striped_train_fill

    # 文字色の検証
    color = str(train_display_settings.get("train_font_color", ""))

    if not re.fullmatch(r"[0-9A-Fa-f]{6}", color):
        train_display_settings["train_font_color"] = (
            train_display_defaults["train_font_color"]
        )
    else:
        train_display_settings["train_font_color"] = color.upper()

    # 共通背景色の検証
    saved_train_fill = str(saved_train_display.get("train_fill") or "")
    train_fill = str(train_display_settings.get("train_fill") or "")
    if re.fullmatch(r"[0-9A-Fa-f]{6}", train_fill):
        train_display_settings["train_fill"] = train_fill.upper()
    else:
        train_display_settings["train_fill"] = (
            train_display_defaults["train_fill"]
        )

    # 新設定がない場合は旧設定から有効・無効を判定する
    if "train_fill_enabled" not in saved_train_display:
        train_display_settings["train_fill_enabled"] = (
            bool(re.fullmatch(r"[0-9A-Fa-f]{6}", saved_train_fill))
            and saved_train_fill.upper() != "FAFAFA"
        )
    elif not isinstance(
        train_display_settings["train_fill_enabled"],
        bool,
    ):
        train_display_settings["train_fill_enabled"] = False

    # 真偽値を検証
    for key in ("use_train_type_short_name", "show_destination"):
        if not isinstance(train_display_settings[key], bool):
            train_display_settings[key] = train_display_defaults[key]

    # 列車種別ごとの表示・非表示
    saved_column_visibility = display_settings.get(
        "train_type_column_visible", {}
    )
    if not isinstance(saved_column_visibility, dict):
        saved_column_visibility = {}

    train_type_column_visible = {}
    saved_legend_visibility = display_settings.get(
        "train_type_legend_visible", {}
    )
    if not isinstance(saved_legend_visibility, dict):
        saved_legend_visibility = {}
    train_type_legend_visible = {}

    if railway is not None:
        for train_type in railway.train_types:
            value = saved_column_visibility.get(
                str(train_type.index),
                saved_column_visibility.get(train_type.index, True),
            )
            train_type_column_visible[train_type.index] = (
                value if isinstance(value, bool) else True
            )
            legend_visible = saved_legend_visibility.get(
                str(train_type.index),
                saved_legend_visibility.get(train_type.index, True),
            )
            train_type_legend_visible[train_type.index] = (
                legend_visible if isinstance(legend_visible, bool) else True
            )

    # タイトルの表示設定（未設定の場合は既定値を使用）
    title_settings = {
        "fill": display_config.title_fill,
        "font_color": display_config.title_font_color,
        "font_name": display_config.title_font_name,
        "font_size": display_config.title_font_size,
        "borders": {
            "top": {
                "enabled": False,
                "color": "000000",
                "style": "thin",
            },
            "bottom": {
                "enabled": False,
                "color": "000000",
                "style": "thin",
            },
            "left": {
                "enabled": False,
                "color": "000000",
                "style": "thin",
            },
            "right": {
                "enabled": False,
                "color": "000000",
                "style": "thin",
            },
        },
    }

    saved_title_settings = display_settings.get("title", {})
    if isinstance(saved_title_settings, dict):
        title_settings.update(saved_title_settings)

    # ヘッダ（下り・上り）の罫線設定
    default_border_side = {
        "enabled": False,
        "color": "000000",
        "style": "thin",
    }

    header_border = {
        side: default_border_side.copy()
        for side in ("top", "bottom", "left", "right")
    }

    saved_header_border = display_settings.get("header_border", {})

    if isinstance(saved_header_border, dict):
        for side in ("top", "bottom", "left", "right"):
            saved_side = saved_header_border.get(side, {})

            if isinstance(saved_side, dict):
                header_border[side].update(saved_side)

    # 保存値の形式を検証し、不正な値は既定値に戻す
    valid_border_styles = {
        "thin",
        "medium",
        "thick",
        "dashed",
        "dotted",
        "double",
    }

    for side in ("top", "bottom", "left", "right"):
        border = header_border[side]

        if not isinstance(border.get("enabled"), bool):
            border["enabled"] = False

        if not re.fullmatch(
            r"[0-9A-Fa-f]{6}",
            str(border.get("color", "")),
        ):
            border["color"] = "000000"
        else:
            border["color"] = border["color"].upper()

        if border.get("style") not in valid_border_styles:
            border["style"] = "thin"

    # 時刻欄の罫線設定
    hour_border = {
        side: default_border_side.copy()
        for side in ("top", "bottom", "left", "right")
    }

    saved_hour_border = display_settings.get("hour_border", {})

    if isinstance(saved_hour_border, dict):
        for side in ("top", "bottom", "left", "right"):
            saved_side = saved_hour_border.get(side, {})

            if isinstance(saved_side, dict):
                hour_border[side].update(saved_side)

    # 保存値の形式を検証し、不正な値は既定値に戻す
    for side in ("top", "bottom", "left", "right"):
        border = hour_border[side]

        if not isinstance(border.get("enabled"), bool):
            border["enabled"] = False

        if not re.fullmatch(
            r"[0-9A-Fa-f]{6}",
            str(border.get("color", "")),
        ):
            border["color"] = "000000"
        else:
            border["color"] = border["color"].upper()

        if border.get("style") not in valid_border_styles:
            border["style"] = "thin"

    # 列車欄の罫線設定
    train_border = {
        side: default_border_side.copy()
        for side in ("top", "bottom", "left", "right")
    }

    saved_train_border = display_settings.get("train_border", {})

    if isinstance(saved_train_border, dict):
        for side in ("top", "bottom", "left", "right"):
            saved_side = saved_train_border.get(side, {})

            if isinstance(saved_side, dict):
                train_border[side].update(saved_side)

    # 保存値の形式を検証し、不正な値は既定値に戻す
    for side in ("top", "bottom", "left", "right"):
        border = train_border[side]

        if not isinstance(border.get("enabled"), bool):
            border["enabled"] = False

        if not re.fullmatch(
            r"[0-9A-Fa-f]{6}",
            str(border.get("color", "")),
        ):
            border["color"] = "000000"
        else:
            border["color"] = border["color"].upper()

        if border.get("style") not in valid_border_styles:
            border["style"] = "thin"

    # 列車情報と分の間の罫線設定
    train_minute_border = default_border_side.copy()

    saved_train_minute_border = display_settings.get(
        "train_minute_border",
        {},
    )

    if isinstance(saved_train_minute_border, dict):
        train_minute_border.update(saved_train_minute_border)

    # 保存値の形式を検証し、不正な値は既定値に戻す
    if not isinstance(train_minute_border.get("enabled"), bool):
        train_minute_border["enabled"] = False

    if not re.fullmatch(
        r"[0-9A-Fa-f]{6}",
        str(train_minute_border.get("color", "")),
    ):
        train_minute_border["color"] = "000000"
    else:
        train_minute_border["color"] = train_minute_border["color"].upper()

    if train_minute_border.get("style") not in valid_border_styles:
        train_minute_border["style"] = "thin"

    legend_border = {
        side: default_border_side.copy()
        for side in _BORDER_SIDES
    }
    saved_legend_border = display_settings.get("legend_border", {})
    if isinstance(saved_legend_border, dict):
        for side in _BORDER_SIDES:
            saved_side = saved_legend_border.get(side, {})
            if isinstance(saved_side, dict):
                legend_border[side].update(saved_side)
    for side in _BORDER_SIDES:
        border = legend_border[side]
        if not isinstance(border.get("enabled"), bool):
            border["enabled"] = False
        border["color"] = _validated_color(
            border.get("color"),
            "000000",
        )
        if border.get("style") not in _BORDER_STYLES:
            border["style"] = "thin"

    saved_colors = settings.get("train_type_colors", {})
    train_type_colors: dict[int, str] = {}

    if isinstance(saved_colors, dict):
        for index, color in saved_colors.items():
            if (
                str(index).isdigit()
                and isinstance(color, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
            ):
                train_type_colors[int(index)] = color.upper()

    saved_type_fills = display_settings.get(
        "train_type_fills",
        settings.get("train_type_fills", {}),
    )
    train_type_fills: dict[int, str] = {}
    if isinstance(saved_type_fills, dict):
        for index, color in saved_type_fills.items():
            if (
                str(index).isdigit()
                and isinstance(color, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
            ):
                train_type_fills[int(index)] = color.upper()

    train_type_minute_highlight_enabled: dict[int, bool] = {}
    saved_highlight_enabled = display_settings.get(
        "train_type_minute_highlight_enabled", {}
    )
    if isinstance(saved_highlight_enabled, dict):
        train_type_minute_highlight_enabled = {
            int(index): enabled
            for index, enabled in saved_highlight_enabled.items()
            if str(index).isdigit() and isinstance(enabled, bool)
        }
    train_type_minute_highlight_fills: dict[int, str] = {}
    saved_highlight_fills = display_settings.get(
        "train_type_minute_highlight_fills", {}
    )
    if isinstance(saved_highlight_fills, dict):
        for index, color in saved_highlight_fills.items():
            if (
                str(index).isdigit()
                and isinstance(color, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
            ):
                train_type_minute_highlight_fills[int(index)] = color.upper()

    timetable_display_defaults = {
        "up_fill": display_config.up_timetable_fill,
        "up_alt_fill": display_config.up_timetable_alt_fill,
        "down_fill": display_config.down_timetable_fill,
        "down_alt_fill": display_config.down_timetable_alt_fill,
    }
    timetable_display_settings = timetable_display_defaults.copy()
    saved_timetable_display = display_settings.get("timetable", {})
    if isinstance(saved_timetable_display, dict):
        timetable_display_settings.update(saved_timetable_display)
    for key, default in (
        ("up_fill", display_config.up_timetable_fill),
        ("up_alt_fill", display_config.up_timetable_alt_fill),
        ("down_fill", display_config.down_timetable_fill),
        ("down_alt_fill", display_config.down_timetable_alt_fill),
    ):
        timetable_display_settings[key] = _validated_color(
            timetable_display_settings.get(key),
            default,
        )

    if railway is not None and station_index is not None:
        station = next(
            (
                item
                for item in railway.stations
                if item.index == station_index
            ),
            None,
        )

        if station is not None:
            timetable = generate_station_timetable(railway, station)
        else:
            error = "選択された駅が見つかりません。"

    train_type_legend = []
    down_destination_legend = []
    up_destination_legend = []

    if railway is not None:
        # 列車種別の凡例
        train_type_legend = [
            {
                "index": train_type.index,
                "name": (
                    train_type.short_name
                    if (
                        train_display_settings["use_train_type_short_name"]
                        and train_type.short_name
                    )
                    else train_type.name
                ),
                "short_name": train_type.short_name or train_type.name,
                "full_name": train_type.name,
                "color": train_type_colors.get(
                    train_type.index,
                    "000000",
                ),
            }
            for train_type in railway.train_types
        ]

    if timetable is not None:
        # 下り・上りそれぞれの行先凡例を作成する
        for hours, destination_legend in (
            (timetable.down, down_destination_legend),
            (timetable.up, up_destination_legend),
        ):
            destinations = {}

            for hour in hours:
                for entry in hour.entries:
                    destination = entry.destination

                    if destination.is_no_mark or destination.short_name:
                        destinations[
                            (destination.index, destination.name)
                        ] = (
                            f"{'無印' if destination.is_no_mark else destination.short_name}"
                            f"＝{destination.name}"
                        )

            destination_legend.extend(destinations.values())

    timetable_layout = (
        _build_timetable_layout(timetable, display_config)
        if timetable is not None
        else None
    )
    center_timetable_layout = (
        _build_center_timetable_layout(
            timetable,
            timetable_layout,
        )
        if timetable is not None and timetable_layout is not None
        else None
    )

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "railway": railway,
            "railway_id": railway_id,
            "error": error,
            "station_index": station_index,
            "timetable": timetable,
            "timetable_layout": timetable_layout,
            "center_timetable_layout": center_timetable_layout,
            "train_column_preview_width": (
                72 * display_config.train_column_width / 7
            ),
            "message": message,
            "train_type_legend": train_type_legend,
            "train_type_colors": train_type_colors,
            "train_type_fills": train_type_fills,
            "train_type_minute_highlight_enabled":
                train_type_minute_highlight_enabled,
            "train_type_minute_highlight_fills":
                train_type_minute_highlight_fills,
            "timetable_display_settings": timetable_display_settings,
            "show_legend": show_legend,
            "show_train_type_legend": show_train_type_legend,
            "display_settings": display_settings,
            "active_tab": active_tab,
            "hour_column_mode": display_config.hour_column_mode,
            "hour_common_fill": (
                display_config.train_fill
                or display_config.timetable_fill
            ),
            "title_settings": title_settings,
            "header_border": header_border,
            "hour_border": hour_border,
            "train_border": train_border,
            "train_minute_border": train_minute_border,
            "legend_border": legend_border,
            "train_display_settings": train_display_settings,
            "train_type_column_visible": train_type_column_visible,
            "train_type_legend_visible": train_type_legend_visible,
            "header_display_settings": header_display_settings,
            "hour_display_settings": hour_display_settings,
            "legend_display_settings": legend_display_settings,
            "down_destination_legend": down_destination_legend,
            "up_destination_legend": up_destination_legend,
        },
    )


@router.get("/", response_class=HTMLResponse)
async def index(request: Request):
    session_id, is_new_session = _get_session_id(request)

    response = _render_page(
        request,
        session_id=session_id,
    )

    return _set_session_cookie(response, session_id, is_new_session)


@router.post("/", response_class=HTMLResponse)
async def upload_oud2(
    request: Request,
    file: UploadFile = File(...),
):
    session_id, is_new_session = _get_session_id(request)
    temp_path = None

    try:
        if not file.filename or not file.filename.lower().endswith(".oud2"):
            raise ValueError("拡張子が .oud2 のファイルを選択してください。")

        file_digest = hashlib.sha256()
        total_bytes = 0
        with NamedTemporaryFile(suffix=".oud2", delete=False) as temp_file:
            temp_path = Path(temp_file.name)

            while True:
                read_size = min(
                    1024 * 1024,
                    MAX_UPLOAD_BYTES - total_bytes + 1,
                )
                chunk = await file.read(read_size)
                if not chunk:
                    break

                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    raise _UploadTooLargeError

                temp_file.write(chunk)
                file_digest.update(chunk)

        file_key = file_digest.hexdigest()

        railway = load_oud2(temp_path)
        railway_id = railway_store.register(railway, file_key, session_id)

        selected_station_index = (
            railway.stations[0].index
            if railway.stations
            else None
        )
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
            station_index=selected_station_index,
        )

    except _UploadTooLargeError:
        response = _render_page(
            request,
            session_id=session_id,
            error=_UPLOAD_TOO_LARGE_ERROR,
        )
    except Exception as exc:
        response = _render_page(
            request,
            session_id=session_id,
            error=f"ファイルを読み込めませんでした: {exc}",
        )

    finally:
        try:
            await file.close()
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    return _set_session_cookie(response, session_id, is_new_session)


@router.post("/station", response_class=HTMLResponse)
async def select_station(
    request: Request,
    railway_id: str = Form(...),
    station_index: int = Form(...),
):
    session_id, is_new_session = _get_session_id(request)
    response = _render_page(
        request,
        session_id=session_id,
        railway_id=railway_id,
        station_index=station_index,
    )

    return _set_session_cookie(response, session_id, is_new_session)


@router.post("/settings", response_class=HTMLResponse)
async def save_settings(
    request: Request,
    railway_id: str = Form(...),
    station_index: str = Form(""),
):
    session_id, is_new_session = _get_session_id(request)

    stored_railway = railway_store.get(railway_id, session_id)
    if stored_railway is None:
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
        )
        return _set_session_cookie(response, session_id, is_new_session)

    railway, file_key = stored_railway
    form_data = await request.form()
    active_tab = _normalize_active_tab(form_data.get("active_tab"))

    station_aliases: dict[str, str] = {}
    station_no_mark: dict[str, bool] = {}

    legend_settings = {
        "show_legend": form_data.get("show_legend") == "true",
        "show_train_type_legend": (
            form_data.get("show_train_type_legend") == "true"
        ),
    }

    for station in railway.stations:
        alias = str(form_data.get(f"alias_{station.index}", "")).strip()
        no_mark = form_data.get(f"no_mark_{station.index}") == "true"

        if alias:
            station_aliases[station.name] = alias

        if no_mark:
            station_no_mark[station.name] = True

    # 既存の表示設定を読み込む
    existing_settings = load_station_settings(session_id, file_key)
    display_settings = existing_settings.get("display_settings", {})

    if not isinstance(display_settings, dict):
        display_settings = {}
    existing_config = _display_config_from_settings(existing_settings)
    hour_column_mode = form_data.get("hour_column_mode")
    display_settings["hour_column_mode"] = (
        hour_column_mode
        if isinstance(hour_column_mode, str)
        and hour_column_mode in {"separate", "center"}
        else "separate"
    )

    # 列車欄の表示設定を取得・保存する
    saved_train_display = display_settings.get("train", {})
    if not isinstance(saved_train_display, dict):
        saved_train_display = {}

    train_display_settings = {}

    for item, choices in _ENTRY_FONT_MODE_CHOICES.items():
        key = f"{item}_font_mode"
        submitted = form_data.get(key)
        saved = saved_train_display.get(key)
        train_display_settings[key] = (
            submitted
            if submitted in choices
            else saved if saved in choices else "independent"
        )

    for key, parser in (
        ("destination_font_name", _optional_font_name),
        ("destination_font_size", _optional_font_size),
        ("destination_font_color", _optional_color),
        ("train_type_font_name", _optional_font_name),
        ("train_type_font_size", _optional_font_size),
        ("train_type_font_color", _optional_color),
        ("minute_font_color", _optional_color),
    ):
        train_display_settings[key] = _submitted_optional(
            form_data,
            saved_train_display,
            key,
            parser,
        )

    for key, default in (
        ("metadata_font_name", existing_config.metadata_font_name),
        ("minute_font_name", existing_config.minute_font_name),
    ):
        submitted = str(form_data.get(key, "")).strip()
        train_display_settings[key] = submitted or saved_train_display.get(
            key, default
        )

    minute_color_mode = str(
        form_data.get(
            "minute_color_mode",
            existing_config.minute_color_mode,
        )
    )

    if minute_color_mode not in ("legend", "custom"):
        minute_color_mode = saved_train_display.get(
            "minute_color_mode",
            existing_config.minute_color_mode,
        )

    if minute_color_mode not in ("legend", "custom"):
        minute_color_mode = existing_config.minute_color_mode

    train_display_settings["minute_color_mode"] = minute_color_mode

    # 列車欄の交互背景色モード
    striped_train_fill = str(
        form_data.get(
            "striped_train_fill",
            existing_config.striped_train_fill,
        )
    )

    if striped_train_fill not in ("none", "both", "metadata", "minute"):
        striped_train_fill = saved_train_display.get(
            "striped_train_fill",
            existing_config.striped_train_fill,
        )

    if striped_train_fill not in ("none", "both", "metadata", "minute"):
        striped_train_fill = existing_config.striped_train_fill

    train_display_settings["striped_train_fill"] = striped_train_fill

    train_display_settings["train_fill_enabled"] = (
        form_data.get("train_fill_enabled") == "true"
    )

    for key, default in (
        ("metadata_font_size", existing_config.metadata_font_size),
        ("minute_font_size", existing_config.minute_font_size),
    ):
        train_display_settings[key] = _valid_font_size(
            form_data.get(key),
            default,
        )

    for key, default in (
        ("train_font_color", existing_config.train_font_color),
        ("train_fill", existing_config.train_fill),
    ):
        submitted = str(form_data.get(key, "")).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted):
            train_display_settings[key] = submitted[1:].upper()
        else:
            train_display_settings[key] = saved_train_display.get(
                key, default
            )

    train_display_settings["use_train_type_short_name"] = (
        form_data.get("use_train_type_short_name") == "true"
    )
    train_display_settings["show_destination"] = (
        form_data.get("show_destination") == "true"
    )

    for key, choices in (
        ("destination_position", ("top", "bottom")),
        ("train_type_position", ("top", "bottom")),
        (
            "metadata_order",
            ("destination_first", "train_type_first"),
        ),
    ):
        submitted = form_data.get(key)
        train_display_settings[key] = (
            _valid_choice(submitted, choices)
            or getattr(existing_config, key)
        )

    for key in ("train_upper_row_height", "train_lower_row_height"):
        submitted = form_data.get(key)
        train_display_settings[key] = (
            _valid_train_row_height(submitted)
            if submitted is not None
            else None
        ) or getattr(existing_config, key)

    submitted_train_column_width = form_data.get("train_column_width")
    train_display_settings["train_column_width"] = (
        existing_config.train_column_width
        if submitted_train_column_width is None
        else (
            _valid_train_column_width(submitted_train_column_width)
            or TimetableDisplayConfig().train_column_width
        )
    )

    display_settings["train"] = train_display_settings
    timetable_fill_defaults = {
        "up_fill": existing_config.up_timetable_fill,
        "up_alt_fill": existing_config.up_timetable_alt_fill,
        "down_fill": existing_config.down_timetable_fill,
        "down_alt_fill": existing_config.down_timetable_alt_fill,
    }
    saved_timetable_display = display_settings.get("timetable", {})
    if not isinstance(saved_timetable_display, dict):
        saved_timetable_display = {}
    display_settings["timetable"] = {
        key: (
            submitted[1:].upper()
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", (submitted := str(
                form_data.get(key, "")
            ).strip()))
            else _validated_color(
                saved_timetable_display.get(key),
                default,
            )
        )
        for key, default in timetable_fill_defaults.items()
    }

    # 列車種別ごとの表示・非表示
    train_type_column_visible = {}

    for train_type in railway.train_types:
        train_type_column_visible[str(train_type.index)] = (
            form_data.get(
                f"train_type_column_visible_{train_type.index}"
            ) == "true"
        )

    display_settings["train_type_column_visible"] = (
        train_type_column_visible
    )

    for key, defaults in (
        (
            "header",
            {
                "font_name": existing_config.header_font_name,
                "font_size": existing_config.header_font_size,
                "font_color": existing_config.header_font_color,
                "fill": existing_config.header_fill,
                "up_header_text": existing_config.up_header_text,
                "down_header_text": existing_config.down_header_text,
            },
        ),
        (
            "hour",
            {
                "font_name": existing_config.hour_font_name,
                "font_size": existing_config.hour_font_size,
                "font_color": existing_config.hour_font_color,
                "fill": existing_config.hour_fill,
            },
        ),
    ):
        saved_style = display_settings.get(key, {})
        if not isinstance(saved_style, dict):
            saved_style = {}
        display_settings[key] = _read_style_settings(
            form_data,
            saved_style,
            defaults,
            key,
        )

    saved_legend_display = display_settings.get("legend", {})
    if not isinstance(saved_legend_display, dict):
        saved_legend_display = {}
    legend_display_defaults = {
        "label_font_name": existing_config.legend_label_font_name,
        "label_font_size": existing_config.legend_label_font_size,
        "label_font_color": existing_config.legend_label_font_color,
        "label_fill": existing_config.legend_label_fill,
        "font_name": existing_config.legend_font_name,
        "font_size": existing_config.legend_font_size,
        "fill": existing_config.legend_fill,
        "font_color": existing_config.legend_font_color,
        "row_height": existing_config.legend_row_height,
        "show_destination_legend": existing_config.show_destination_legend,
    }

    def read_legend_font_name(field_name: str) -> str:
        submitted = str(form_data.get(field_name, "")).strip()
        return (
            submitted[:100]
            if submitted
            else saved_legend_display.get(
                field_name,
                legend_display_defaults[field_name],
            )
        )

    def read_legend_font_size(field_name: str) -> int:
        return _valid_font_size(
            form_data.get(field_name),
            legend_display_defaults[field_name],
        )

    def read_legend_color(field_name: str) -> str:
        submitted = str(form_data.get(field_name, "")).strip()
        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted):
            return submitted[1:].upper()
        return _validated_color(
            saved_legend_display.get(field_name),
            legend_display_defaults[field_name],
        )

    try:
        legend_row_height = float(
            form_data.get(
                "legend_row_height",
                str(existing_config.legend_row_height),
            )
        )
    except (TypeError, ValueError):
        legend_row_height = existing_config.legend_row_height
    if not 10 <= legend_row_height <= 100:
        legend_row_height = existing_config.legend_row_height

    display_settings["legend"] = {
        "label_font_name": read_legend_font_name("label_font_name"),
        "label_font_size": read_legend_font_size("label_font_size"),
        "label_font_color": read_legend_color("label_font_color"),
        "label_fill": read_legend_color("label_fill"),
        "font_name": read_legend_font_name("font_name"),
        "font_size": read_legend_font_size("font_size"),
        "fill": read_legend_color("fill"),
        "font_color": read_legend_color("font_color"),
        "row_height": legend_row_height,
        "show_destination_legend": (
            form_data.get("show_destination_legend") == "true"
        ),
        "show_up_destination_legend": (
            form_data.get("show_up_destination_legend") == "true"
        ),
        "show_down_destination_legend": (
            form_data.get("show_down_destination_legend") == "true"
        ),
    }
    display_settings["show_legend"] = (
        form_data.get("show_legend") == "true"
    )
    display_settings["show_train_type_legend"] = (
        form_data.get("show_train_type_legend") == "true"
    )

    display_settings["train_type_legend_visible"] = {
        str(train_type.index): (
            form_data.get(
                f"train_type_legend_visible_{train_type.index}"
            ) == "true"
        )
        for train_type in railway.train_types
    }

    # タイトル設定を取得する
    title_settings = display_settings.get("title", {})
    if not isinstance(title_settings, dict):
        title_settings = {}

    # タイトルの背景色を取得する
    title_fill = None

    if form_data.get("title_fill_enabled") == "true":
        submitted_fill = str(form_data.get("title_fill", "")).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_fill):
            title_fill = submitted_fill[1:].upper()
        else:
            title_fill = title_settings.get("fill")

    # タイトルの文字色を取得する
    submitted_font_color = str(
        form_data.get("title_font_color", "")
    ).strip()

    if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_font_color):
        title_font_color = submitted_font_color[1:].upper()
    else:
        title_font_color = title_settings.get(
            "font_color",
            existing_config.title_font_color,
        )

    # タイトルのフォント名を取得する
    submitted_font_name = str(
        form_data.get("title_font_name", "")
    ).strip()

    title_font_name = (
        submitted_font_name[:100]
        if submitted_font_name
        else title_settings.get(
            "font_name",
            existing_config.title_font_name,
        )
    )

    # タイトルのフォントサイズを取得する
    try:
        title_font_size = int(
            form_data.get(
                "title_font_size",
                str(existing_config.title_font_size),
            )
        )
    except (TypeError, ValueError):
        title_font_size = title_settings.get(
            "font_size",
            existing_config.title_font_size,
        )

    if not 6 <= title_font_size <= 72:
        title_font_size = title_settings.get(
            "font_size",
            existing_config.title_font_size,
        )

    # タイトルの罫線設定を取得する
    saved_borders = title_settings.get("borders", {})

    if not isinstance(saved_borders, dict):
        saved_borders = {}

    title_borders = {}

    valid_border_styles = {
        "thin",
        "medium",
        "thick",
        "dashed",
        "dotted",
        "double",
    }

    for side in ("top", "bottom", "left", "right"):
        saved_border = saved_borders.get(side, {})

        if not isinstance(saved_border, dict):
            saved_border = {}

        # 罫線の有効・無効
        border_enabled = (
            form_data.get(f"title_border_{side}_enabled") == "true"
        )

        # 罫線の色
        submitted_border_color = str(
            form_data.get(f"title_border_{side}_color", "")
        ).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_border_color):
            border_color = submitted_border_color[1:].upper()
        else:
            border_color = saved_border.get("color", "000000")

        # 罫線の線種
        submitted_border_style = str(
            form_data.get(f"title_border_{side}_style", "")
        ).strip()

        if submitted_border_style in valid_border_styles:
            border_style = submitted_border_style
        else:
            border_style = saved_border.get("style", "thin")

        title_borders[side] = {
            "enabled": border_enabled,
            "color": border_color,
            "style": border_style,
        }

    # タイトル設定を保存用の辞書にまとめる
    title_settings = {
        "fill": title_fill,
        "font_color": title_font_color,
        "font_name": title_font_name,
        "font_size": title_font_size,
        "borders": title_borders,
    }

    display_settings["title"] = title_settings

    # ヘッダ（下り・上り）の罫線設定を取得する
    saved_header_border = display_settings.get("header_border", {})

    if not isinstance(saved_header_border, dict):
        saved_header_border = {}

    header_border = {}

    for side in ("top", "bottom", "left", "right"):
        saved_border = saved_header_border.get(side, {})

        if not isinstance(saved_border, dict):
            saved_border = {}

        # 罫線の有効・無効
        border_enabled = (
            form_data.get(f"header_border_{side}_enabled") == "true"
        )

        # 罫線の色
        submitted_border_color = str(
            form_data.get(f"header_border_{side}_color", "")
        ).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_border_color):
            border_color = submitted_border_color[1:].upper()
        else:
            border_color = saved_border.get("color", "000000")

        # 罫線の線種
        submitted_border_style = str(
            form_data.get(f"header_border_{side}_style", "")
        ).strip()

        if submitted_border_style in valid_border_styles:
            border_style = submitted_border_style
        else:
            border_style = saved_border.get("style", "thin")

        header_border[side] = {
            "enabled": border_enabled,
            "color": border_color,
            "style": border_style,
        }

    display_settings["header_border"] = header_border

    # 時刻欄の罫線設定を取得する
    saved_hour_border = display_settings.get("hour_border", {})

    if not isinstance(saved_hour_border, dict):
        saved_hour_border = {}

    hour_border = {}

    for side in ("top", "bottom", "left", "right"):
        saved_border = saved_hour_border.get(side, {})

        if not isinstance(saved_border, dict):
            saved_border = {}

        # 罫線の有効・無効
        border_enabled = (
            form_data.get(f"hour_border_{side}_enabled") == "true"
        )

        # 罫線の色
        submitted_border_color = str(
            form_data.get(f"hour_border_{side}_color", "")
        ).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_border_color):
            border_color = submitted_border_color[1:].upper()
        else:
            border_color = saved_border.get("color", "000000")

        # 罫線の線種
        submitted_border_style = str(
            form_data.get(f"hour_border_{side}_style", "")
        ).strip()

        if submitted_border_style in valid_border_styles:
            border_style = submitted_border_style
        else:
            border_style = saved_border.get("style", "thin")

        hour_border[side] = {
            "enabled": border_enabled,
            "color": border_color,
            "style": border_style,
        }

    display_settings["hour_border"] = hour_border

    # 列車欄の罫線設定を取得・保存する
    saved_train_border = display_settings.get("train_border", {})

    if not isinstance(saved_train_border, dict):
        saved_train_border = {}

    train_border = {}

    for side in ("top", "bottom", "left", "right"):
        saved_border = saved_train_border.get(side, {})

        if not isinstance(saved_border, dict):
            saved_border = {}

        # 罫線の有効・無効
        border_enabled = (
            form_data.get(f"train_border_{side}_enabled") == "true"
        )

        # 罫線の色
        submitted_border_color = str(
            form_data.get(f"train_border_{side}_color", "")
        ).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_border_color):
            border_color = submitted_border_color[1:].upper()
        else:
            border_color = saved_border.get("color", "000000")

        # 罫線の線種
        submitted_border_style = str(
            form_data.get(f"train_border_{side}_style", "")
        ).strip()

        if submitted_border_style in valid_border_styles:
            border_style = submitted_border_style
        else:
            border_style = saved_border.get("style", "thin")

        train_border[side] = {
            "enabled": border_enabled,
            "color": border_color,
            "style": border_style,
        }

    display_settings["train_border"] = train_border

    # 列車情報と分の間の罫線設定を取得・保存する
    saved_train_minute_border = display_settings.get(
        "train_minute_border",
        {},
    )

    if not isinstance(saved_train_minute_border, dict):
        saved_train_minute_border = {}

    # 罫線の有効・無効
    train_minute_border_enabled = (
        form_data.get("train_minute_border_enabled") == "true"
    )

    # 罫線の色
    submitted_train_minute_color = str(
        form_data.get("train_minute_border_color", "")
    ).strip()

    if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_train_minute_color):
        train_minute_border_color = submitted_train_minute_color[1:].upper()
    else:
        train_minute_border_color = saved_train_minute_border.get(
            "color",
            "000000",
        )

    # 罫線の線種
    submitted_train_minute_style = str(
        form_data.get("train_minute_border_style", "")
    ).strip()

    if submitted_train_minute_style in valid_border_styles:
        train_minute_border_style = submitted_train_minute_style
    else:
        train_minute_border_style = saved_train_minute_border.get(
            "style",
            "thin",
        )

    display_settings["train_minute_border"] = {
        "enabled": train_minute_border_enabled,
        "color": train_minute_border_color,
        "style": train_minute_border_style,
    }

    saved_legend_border = display_settings.get("legend_border", {})
    if not isinstance(saved_legend_border, dict):
        saved_legend_border = {}
    legend_border = {}
    for side in _BORDER_SIDES:
        saved_border = saved_legend_border.get(side, {})
        if not isinstance(saved_border, dict):
            saved_border = {}

        submitted_color = str(
            form_data.get(f"legend_border_{side}_color", "")
        ).strip()
        color = (
            submitted_color[1:].upper()
            if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_color)
            else _validated_color(saved_border.get("color"), "000000")
        )
        submitted_style = str(
            form_data.get(f"legend_border_{side}_style", "")
        ).strip()
        style = (
            submitted_style
            if submitted_style in _BORDER_STYLES
            else saved_border.get("style", "thin")
        )
        legend_border[side] = {
            "enabled": (
                form_data.get(f"legend_border_{side}_enabled") == "true"
            ),
            "color": color,
            "style": (
                style if style in _BORDER_STYLES else "thin"
            ),
        }
    display_settings["legend_border"] = legend_border

    # 既存の列車種別の色設定を読み込む
    saved_colors = existing_settings.get("train_type_colors", {})

    train_type_colors: dict[int, str] = {}

    if isinstance(saved_colors, dict):
        for index, color in saved_colors.items():
            if (
                str(index).isdigit()
                and isinstance(color, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
            ):
                train_type_colors[int(index)] = color.upper()

    for train_type in railway.train_types:
        field_name = f"train_type_color_{train_type.index}"
        submitted_color = str(form_data.get(field_name, "")).strip()

        if re.fullmatch(r"#[0-9A-Fa-f]{6}", submitted_color):
            train_type_colors[train_type.index] = submitted_color[1:].upper()

    # 列車種別の背景色設定を読み込む
    train_type_fills: dict[int, str] = {}
    saved_type_fills = existing_settings.get("train_type_fills", {})

    if isinstance(saved_type_fills, dict):
        for index, color in saved_type_fills.items():
            if (
                str(index).isdigit()
                and isinstance(color, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
            ):
                train_type_fills[int(index)] = color.upper()

    # 分強調色設定を読み込む
    train_type_minute_highlight_fills: dict[int, str] = {}
    saved_highlight_fills = display_settings.get(
        "train_type_minute_highlight_fills", {}
    )

    if isinstance(saved_highlight_fills, dict):
        for index, color in saved_highlight_fills.items():
            if (
                str(index).isdigit()
                and isinstance(color, str)
                and re.fullmatch(r"[0-9A-Fa-f]{6}", color)
            ):
                train_type_minute_highlight_fills[int(index)] = (
                    color.upper()
                )

    train_type_minute_highlight_enabled: dict[int, bool] = {}

    for train_type in railway.train_types:
        index = train_type.index

        # 列車種別の背景色
        fill_hex_field = f"train_type_fill_hex_{index}"
        submitted_fill = str(
            form_data.get(fill_hex_field, "")
        ).strip()

        if submitted_fill == "":
            train_type_fills.pop(index, None)
        elif re.fullmatch(r"#?[0-9A-Fa-f]{6}", submitted_fill):
            train_type_fills[index] = submitted_fill.lstrip("#").upper()

        # 分強調の有効・無効
        highlight_field = f"train_type_minute_highlight_{index}"
        train_type_minute_highlight_enabled[index] = (
            form_data.get(highlight_field) == "true"
        )

        # 分強調色
        highlight_fill_hex_field = (
            f"train_type_minute_highlight_fill_hex_{index}"
        )
        submitted_highlight_fill = str(
            form_data.get(highlight_fill_hex_field, "")
        ).strip()

        if submitted_highlight_fill == "":
            train_type_minute_highlight_fills.pop(index, None)
        elif re.fullmatch(
            r"#?[0-9A-Fa-f]{6}",
            submitted_highlight_fill,
        ):
            train_type_minute_highlight_fills[index] = (
                submitted_highlight_fill.lstrip("#").upper()
            )

    display_settings["train_type_fills"] = {
        str(index): color
        for index, color in train_type_fills.items()
    }
    display_settings["train_type_minute_highlight_enabled"] = (
        train_type_minute_highlight_enabled
    )
    display_settings["train_type_minute_highlight_fills"] = {
        str(index): color
        for index, color in train_type_minute_highlight_fills.items()
    }


    save_station_settings(
        session_id=session_id,
        file_key=file_key,
        station_aliases=station_aliases,
        station_no_mark=station_no_mark,
        train_type_colors=train_type_colors,
        train_type_fills=train_type_fills,
        legend_settings=legend_settings,
        display_settings=display_settings,
    )

    selected_index = None
    if station_index.strip():
        try:
            selected_index = int(station_index)
        except ValueError:
            selected_index = None

    response = _render_page(
        request,
        session_id=session_id,
        railway_id=railway_id,
        station_index=selected_index,
        message="駅設定・列車種別の色設定を保存しました。",
        active_tab=active_tab,
    )

    return _set_session_cookie(response, session_id, is_new_session)


@router.post("/export/excel")
async def export_excel(
    request: Request,
    railway_id: str = Form(...),
    station_index: int = Form(...),
):
    session_id, is_new_session = _get_session_id(request)
    stored_railway = railway_store.get(railway_id, session_id)

    if stored_railway is None:
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
        )
        return _set_session_cookie(response, session_id, is_new_session)

    railway, file_key = stored_railway
    station = next(
        (item for item in railway.stations if item.index == station_index),
        None,
    )
    if station is None:
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
            error="選択された駅が見つかりません。",
        )
        return _set_session_cookie(response, session_id, is_new_session)

    await save_settings(request, railway_id, str(station_index))
    settings = load_station_settings(session_id, file_key)
    railway = _apply_station_settings(railway, settings)
    station = next(
        item for item in railway.stations if item.index == station_index
    )
    timetable = generate_station_timetable(railway, station)
    display_config = _display_config_from_settings(settings)

    with NamedTemporaryFile(suffix=".xlsx", delete=False) as output_file:
        output_path = Path(output_file.name)

    complete = False
    try:
        export_station_timetable(
            timetable,
            output_path,
            display_config,
        )
        safe_station_name = re.sub(r'[\\/:*?"<>|]+', "_", station.name)
        filename = f"{safe_station_name}_時刻表.xlsx"
        response = FileResponse(
            output_path,
            media_type=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            filename=filename,
            background=BackgroundTask(output_path.unlink, missing_ok=True),
        )
        complete = True
        return _set_session_cookie(response, session_id, is_new_session)
    finally:
        if not complete:
            output_path.unlink(missing_ok=True)


```

## .\tests\web\test_railway_store.py
```py
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from src.models.railway import Railway
from src.web.railway_store import (
    MAX_RAILWAYS,
    MAX_RAILWAYS_PER_SESSION,
    RAILWAY_TTL,
    RailwayStore,
)


class MutableClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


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

    clock.advance(RAILWAY_TTL - timedelta(minutes=1))
    assert store.get(railway_id, "session-a") is not None
    clock.advance(RAILWAY_TTL - timedelta(minutes=1))
    assert store.get(railway_id, "session-a") is not None


def test_global_limit_evicts_oldest_railway() -> None:
    clock = MutableClock()
    store = RailwayStore(clock)
    railway_ids = []

    for index in range(MAX_RAILWAYS):
        railway_ids.append(
            store.register(_railway(str(index)), str(index), f"session-{index}")
        )
        clock.advance(timedelta(seconds=1))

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
        clock.advance(timedelta(seconds=1))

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
        clock.advance(timedelta(seconds=1))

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

```

## .\tests\web\test_routes.py
```py
import re
from copy import deepcopy
from dataclasses import fields
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.requests import Request
from openpyxl import load_workbook
import pytest

from src.application.station_timetable import generate_station_timetable
from src.models.railway import Railway
from src.models.station import Station
from src.models.timetable import StationTimetable, TimetableEntry, TimetableHour
from src.models.train_type import TrainType
from src.timetable.display_config import TimetableDisplayConfig
from src.web import routes
from src.web.main import app
from src.web.railway_store import (
    MAX_UPLOAD_BYTES,
    RAILWAY_TTL,
    RailwayStore,
)


@pytest.fixture(autouse=True)
def _fresh_railway_store(monkeypatch) -> None:
    monkeypatch.setattr(routes, "railway_store", RailwayStore())


def _register_railway(
    railway: Railway,
    file_key: str,
    *,
    session_id: str = "test-session",
) -> str:
    return routes.railway_store.register(railway, file_key, session_id)


def _test_client(session_id: str = "test-session") -> TestClient:
    return TestClient(app, cookies={"session_id": session_id})


def _layout_entry(
    *,
    index: int = 0,
    no_mark: bool = False,
    train_type_index: int = 0,
) -> TimetableEntry:
    return TimetableEntry(
        minute=7 + index,
        destination=Station(
            index=index,
            name=f"Destination {index}",
            short_name=f"D{index}",
            is_no_mark=no_mark,
        ),
        train_type=TrainType(train_type_index, "Express", "Exp"),
        train_number=f"T{index}",
    )


def _layout_timetable(
    *,
    down_entries: list[TimetableEntry] | None = None,
    up_entries: list[TimetableEntry] | None = None,
) -> StationTimetable:
    return StationTimetable(
        station_name="Test",
        down=[TimetableHour(4, down_entries or [])],
        up=[TimetableHour(4, up_entries or [])],
        train_types=[TrainType(0, "Express", "Exp")],
    )


def _hour_layout(layout_data: dict, direction: str, hour: int = 4) -> dict:
    hour_data = next(
        item
        for item in layout_data[direction]
        if item["hour"] == hour
    )
    return {
        **hour_data,
        "entries": [
            {
                **entry,
                "rows": [
                    [
                        {
                            key: value
                            for key, value in item.items()
                            if key not in {"font_name", "font_size", "font_color"}
                        }
                        for item in row
                    ]
                    for row in entry["rows"]
                ],
            }
            for entry in hour_data["entries"]
        ],
    }


def _render_layout_page(
    monkeypatch,
    parsed_railway,
    timetable: StationTimetable,
    *,
    train_settings: dict | None = None,
    train_type_column_visible: dict | None = None,
    hour_column_mode: str = "separate",
    display_settings_overrides: dict | None = None,
    legacy_legend_settings: dict | None = None,
) -> str:
    file_key = "layout-html-file"
    display_settings = dict(display_settings_overrides or {})
    display_settings.update(
        {
            "train": {
                **display_settings.get("train", {}),
                **(train_settings or {}),
            },
            "train_type_column_visible": train_type_column_visible or {},
            "hour_column_mode": hour_column_mode,
        }
    )
    settings = {
        "display_settings": display_settings,
        "legend_settings": legacy_legend_settings or {},
    }
    railway_id = _register_railway(
        parsed_railway,
        file_key,
        session_id="layout-html-session",
    )
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: settings,
    )
    monkeypatch.setattr(
        routes,
        "generate_station_timetable",
        lambda *_args: timetable,
    )

    def render_template(*, request, name, context):
        test_request = Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/",
                "raw_path": b"/",
                "query_string": b"",
                "headers": [],
                "server": ("testserver", 80),
                "client": ("testclient", 50000),
                "app": app,
            }
        )

        return routes.templates.env.get_template(name).render(
            **context,
            request=test_request,
        )

    monkeypatch.setattr(routes.templates, "TemplateResponse", render_template)
    return routes._render_page(
        request=None,
        session_id="layout-html-session",
        railway_id=railway_id,
        station_index=parsed_railway.stations[0].index,
    )


_SETTINGS_TAB_IDS = (
    "stations",
    "title",
    "header",
    "hour",
    "train",
    "legend",
)


def _settings_form_segment(html: str) -> str:
    start = html.index('<form id="settings-form"')
    end = html.index("</form>", start)
    return html[start:end]


def _settings_panel_segment(html: str, tab_id: str) -> str:
    start = html.index(f'id="settings-panel-{tab_id}"')
    end = html.index("</form>", start)

    for candidate in _SETTINGS_TAB_IDS:
        candidate_start = html.find(
            f'id="settings-panel-{candidate}"',
            start + 1,
        )
        if candidate_start != -1 and candidate_start < end:
            end = candidate_start

    return html[start:end]


def _post_settings(
    monkeypatch,
    parsed_railway,
    *,
    active_tab: str | None = None,
) -> str:
    file_key = "settings-tabs-file"
    saved_settings = {}
    railway_id = _register_railway(
        parsed_railway,
        file_key,
        session_id="settings-tabs-session",
    )
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)

    form_data = {
        "railway_id": railway_id,
        "station_index": str(parsed_railway.stations[0].index),
    }
    if active_tab is not None:
        form_data["active_tab"] = active_tab

    response = _test_client("settings-tabs-session").post(
        "/settings",
        data=form_data,
    )
    assert response.status_code == 200
    return response.text


def test_station_settings_copy_reuses_station_copies_across_stop_times(
    parsed_railway,
) -> None:
    original_station_values = [
        (station.short_name, station.is_no_mark)
        for station in parsed_railway.stations
    ]
    aliases = {
        station.name: f"Alias{station.index}"
        for station in parsed_railway.stations
    }
    no_mark = {parsed_railway.stations[0].name: True}

    updated_railway = routes._apply_station_settings(
        parsed_railway,
        {
            "station_aliases": aliases,
            "station_no_mark": no_mark,
        },
    )

    assert updated_railway is not parsed_railway
    assert updated_railway.stations is not parsed_railway.stations
    assert updated_railway.train_types is parsed_railway.train_types
    assert updated_railway.diagrams is not parsed_railway.diagrams

    copied_stations = {
        id(original): copied
        for original, copied in zip(
            parsed_railway.stations,
            updated_railway.stations,
            strict=True,
        )
    }
    assert all(
        copied is not original
        for original, copied in zip(
            parsed_railway.stations,
            updated_railway.stations,
            strict=True,
        )
    )
    assert updated_railway.stations[0].is_no_mark is True
    assert [
        (station.short_name, station.is_no_mark)
        for station in parsed_railway.stations
    ] == original_station_values

    for original_diagram, copied_diagram in zip(
        parsed_railway.diagrams,
        updated_railway.diagrams,
        strict=True,
    ):
        assert copied_diagram is not original_diagram
        for original_train, copied_train in zip(
            original_diagram.trains,
            copied_diagram.trains,
            strict=True,
        ):
            assert copied_train is not original_train
            for original_stop, copied_stop in zip(
                original_train.stop_times,
                copied_train.stop_times,
                strict=True,
            ):
                assert copied_stop is not original_stop
                assert copied_stop.station is copied_stations[
                    id(original_stop.station)
                ]
                assert copied_stop.station.short_name == aliases[
                    original_stop.station.name
                ]
                assert copied_stop.station is not original_stop.station


def test_preview_uses_station_settings_without_mutating_stored_railway(
    parsed_railway,
    monkeypatch,
) -> None:
    session_id = "preview-session"
    railway_id = _register_railway(
        parsed_railway,
        "preview-file",
        session_id=session_id,
    )
    aliases = {
        station.name: f"Alias{station.index}"
        for station in parsed_railway.stations
    }
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: {"station_aliases": aliases},
    )
    generated = []
    generate = routes.generate_station_timetable

    def capture_generation(railway, station):
        timetable = generate(railway, station)
        generated.append((railway, station, timetable))
        return timetable

    monkeypatch.setattr(
        routes,
        "generate_station_timetable",
        capture_generation,
    )

    response = _test_client(session_id).post(
        "/station",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
        },
    )

    assert response.status_code == 200
    assert generated
    generated_railway, generated_station, timetable = generated[0]
    assert generated_railway is not parsed_railway
    assert generated_station is generated_railway.stations[0]
    destinations = [
        entry.destination
        for hour in timetable.down + timetable.up
        for entry in hour.entries
    ]
    assert destinations
    assert all(
        destination.short_name == aliases[destination.name]
        for destination in destinations
    )
    assert all(
        station.short_name == "" and not station.is_no_mark
        for station in parsed_railway.stations
    )
    assert routes.railway_store.get(railway_id, session_id) == (
        parsed_railway,
        "preview-file",
    )


def test_display_config_includes_web_display_options() -> None:
    config = routes._display_config_from_settings(
        {
            "train_type_colors": {"2": "A1B2C3"},
            "display_settings": {
                "header": {
                    "font_name": "Header Font",
                    "font_size": 14,
                    "font_color": "123456",
                    "fill": "654321",
                    "up_header_text": "北行",
                    "down_header_text": "南行",
                    "up_fill": "CFE2F3",
                    "down_fill": "FCE5CD",
                },
                "hour": {
                    "font_name": "Hour Font",
                    "font_size": 11,
                    "font_color": "ABCDEF",
                    "fill": "FEDCBA",
                },
                "legend": {
                    "label_font_name": "Label Font",
                    "label_font_size": 10,
                    "label_font_color": "111111",
                    "label_fill": "222222",
                    "font_name": "Legend Font",
                    "font_size": 9,
                    "fill": "333333",
                    "row_height": 30,
                    "show_destination_legend": False,
                },
                "legend_border": {
                    "bottom": {
                        "enabled": True,
                        "color": "445566",
                        "style": "double",
                    }
                },
                "train_type_legend_visible": {"2": False},
            },
        }
    )

    assert (config.header_font_name, config.header_font_size) == (
        "Header Font",
        14,
    )
    assert (config.header_font_color, config.header_fill) == (
        "123456",
        "654321",
    )
    assert config.up_header_text == "北行"
    assert config.down_header_text == "南行"
    assert config.up_header_fill == "CFE2F3"
    assert config.down_header_fill == "FCE5CD"
    assert (config.hour_font_name, config.hour_fill) == (
        "Hour Font",
        "FEDCBA",
    )
    assert config.legend_label_font_name == "Label Font"
    assert config.legend_font_name == "Legend Font"
    assert config.legend_row_height == 30
    assert config.show_destination_legend is False
    assert config.legend_border.bottom.enabled is True
    assert config.legend_border.bottom.style == "double"
    assert config.train_type_colors[2] == "A1B2C3"
    assert config.train_type_visible[2] is False


def test_display_config_defaults_title_and_hour_fill_to_none() -> None:
    config = routes._display_config_from_settings({})

    assert config.title_fill is None
    assert config.hour_fill is None
    assert config.hour_font_color == "000000"


def test_empty_web_settings_match_model_defaults() -> None:
    expected = TimetableDisplayConfig()
    actual = routes._display_config_from_settings({})

    assert actual == expected
    for item in fields(expected):
        assert type(getattr(actual, item.name)) is type(
            getattr(expected, item.name)
        )


@pytest.mark.parametrize(
    ("train_settings", "expected_fill"),
    [
        ({}, None),
        ({"train_fill": "A1B2C3"}, "A1B2C3"),
        ({"train_fill": "FAFAFA"}, None),
        (
            {
                "train_fill": "A1B2C3",
                "train_fill_enabled": False,
            },
            None,
        ),
        (
            {
                "train_fill": "FAFAFA",
                "train_fill_enabled": True,
            },
            "FAFAFA",
        ),
        (
            {
                "train_fill": "not-a-color",
                "train_fill_enabled": True,
            },
            None,
        ),
    ],
)
def test_display_config_train_fill_defaults_and_legacy_settings(
    train_settings: dict,
    expected_fill: str | None,
) -> None:
    config = routes._display_config_from_settings(
        {"display_settings": {"train": train_settings}}
    )

    assert config.train_fill == expected_fill


@pytest.mark.parametrize(
    ("train_settings", "expected_color", "is_enabled"),
    [
        ({}, "#FAFAFA", False),
        (
            {
                "train_fill": "A1B2C3",
                "train_fill_enabled": False,
            },
            "#A1B2C3",
            False,
        ),
    ],
)
def test_train_fill_form_keeps_swatch_and_disabled_saved_color(
    monkeypatch,
    parsed_railway,
    train_settings: dict,
    expected_color: str,
    is_enabled: bool,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
        train_settings=train_settings,
    )
    fill_input = html.split('id="train_fill"', 1)[1].split(">", 1)[0]
    enabled_input = html.split(
        'id="train_fill_enabled"',
        1,
    )[1].split(">", 1)[0]

    assert f'value="{expected_color}"' in fill_input
    assert ("checked" in enabled_input) is is_enabled


def test_web_form_defaults_follow_model_font_settings(
    monkeypatch,
    parsed_railway,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
    )

    assert re.search(
        r'name="metadata_font_size"[^>]+value="6"',
        html,
    )
    assert re.search(
        r'name="minute_font_size"[^>]+value="10"',
        html,
    )
    assert re.search(
        r'<option\s+value="custom"\s+selected',
        html,
    )


def test_explicit_none_and_missing_optional_settings_use_model_defaults() -> None:
    missing = routes._display_config_from_settings({})
    explicit_none = routes._display_config_from_settings(
        {
            "display_settings": {
                "header": {"fill": None},
                "train": {"minute_font_color": None},
            }
        }
    )

    assert missing.header_fill is None
    assert explicit_none.header_fill is None
    assert missing.minute_font_color is None
    assert explicit_none.minute_font_color is None


@pytest.mark.parametrize(
    ("fill", "expected_fill"),
    [(None, None), ("", None), ("a1b2c3", "A1B2C3")],
)
def test_display_config_preserves_hour_fill(
    fill: str | None,
    expected_fill: str | None,
) -> None:
    config = routes._display_config_from_settings(
        {"display_settings": {"hour": {"fill": fill}}}
    )

    assert config.hour_fill == expected_fill


@pytest.mark.parametrize(
    ("mode", "expected_patterns"),
    [
        (
            "separate",
            [
                r'class="hour-cell[^"]*"\s+'
                r'data-direction="up"\s+data-hour="4"',
                r'class="hour-cell[^"]*"\s+'
                r'data-direction="down"\s+data-hour="4"',
            ],
        ),
        (
            "center",
            [
                r'class="hour-cell center-hour-cell"\s+'
                r'data-hour="4"\s+data-hour-row-count="\d+"',
            ],
        ),
    ],
)
def test_hour_cells_render_fallback_background_data(
    monkeypatch,
    parsed_railway,
    mode: str,
    expected_patterns: list[str],
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(
            up_entries=[_layout_entry()],
            down_entries=[_layout_entry(index=1)],
        ),
        hour_column_mode=mode,
        display_settings_overrides={
            "hour": {"fill": None},
            "timetable": {
                "up_fill": "112233",
                "up_alt_fill": "223344",
                "down_fill": "334455",
                "down_alt_fill": "445566",
            },
        },
    )

    for pattern in expected_patterns:
        assert re.search(pattern, html)
    if mode == "center":
        assert 'data-common-fill="#FAFAFA"' in html


@pytest.mark.parametrize("mode", ["separate", "center"])
def test_hour_fill_renders_explicit_color_in_each_layout(
    monkeypatch,
    parsed_railway,
    mode: str,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
        hour_column_mode=mode,
        display_settings_overrides={
            "hour": {"fill": "A1B2C3"},
        },
    )

    assert "background-color: #A1B2C3" in html


def test_center_hour_fallback_uses_enabled_common_fill(
    monkeypatch,
    parsed_railway,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
        train_settings={
            "train_fill_enabled": True,
            "train_fill": "A1B2C3",
        },
        hour_column_mode="center",
        display_settings_overrides={"hour": {"fill": None}},
    )

    assert 'data-common-fill="#A1B2C3"' in html


@pytest.mark.parametrize(
    ("fill", "has_background"),
    [("A1B2C3", True), (None, False)],
)
def test_title_fill_is_only_rendered_when_configured(
    monkeypatch,
    parsed_railway,
    fill: str | None,
    has_background: bool,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
        display_settings_overrides={"title": {"fill": fill}},
    )
    title_match = re.search(
        r'<div\s+id="timetable-title"[^>]*style="([^"]*)"',
        html,
    )

    assert title_match is not None
    assert ("background-color:" in title_match.group(1)) is has_background


def test_css_does_not_force_background_on_title_or_hour_cells() -> None:
    css_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "web"
        / "static"
        / "css"
        / "style.css"
    )
    css = css_path.read_text(encoding="utf-8")

    for selector in (
        r"\.timetable-title",
        r"\.station-timetable \.hour-cell",
        r"\.center-timetable-grid > \.center-hour-cell",
    ):
        rule = re.search(rf"{selector}\s*\{{([^}}]*)\}}", css)
        assert rule is not None
        assert "background" not in rule.group(1)


def test_display_config_uses_model_header_fill_and_legacy_settings() -> None:
    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "header": {
                    "fill": "D9EAD3",
                }
            }
        }
    )

    assert config.header_fill == "D9EAD3"
    assert config.up_header_text == "上り"
    assert config.down_header_text == "下り"
    assert config.up_header_fill is None
    assert config.down_header_fill is None

    default_config = routes._display_config_from_settings({})
    assert default_config.header_fill is None
    assert default_config.header_font_color == "FAFAFA"
    assert default_config.up_header_fill is None
    assert default_config.down_header_fill is None


def test_default_header_fill_remains_available_to_preview_css() -> None:
    css_path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "web"
        / "static"
        / "css"
        / "style.css"
    )
    css = css_path.read_text(encoding="utf-8")
    rule = re.search(r"\.direction-title\s*\{([^}]*)\}", css)

    assert rule is not None
    assert "background: #d9ead3;" in rule.group(1)


def test_legacy_station_legend_setting_is_ignored(
    monkeypatch,
    parsed_railway,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
        legacy_legend_settings={"show_station_legend": True},
    )

    assert "show_station_legend" not in html


def test_web_preview_respects_destination_legend_visibility(
    monkeypatch,
    parsed_railway,
) -> None:
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        _layout_timetable(up_entries=[_layout_entry()]),
        display_settings_overrides={
            "legend": {"show_destination_legend": False},
        },
    )

    assert re.search(
        r'id="up-destination-legend"\s+'
        r'class="destination-legend is-hidden"',
        html,
    )


def test_display_config_train_layout_defaults_and_saved_values() -> None:
    defaults = TimetableDisplayConfig()
    config = routes._display_config_from_settings({})

    assert config.destination_position == defaults.destination_position
    assert config.train_type_position == defaults.train_type_position
    assert config.metadata_order == defaults.metadata_order
    assert config.train_upper_row_height == defaults.train_upper_row_height
    assert config.train_lower_row_height == defaults.train_lower_row_height

    saved_settings = {
        "display_settings": {
            "train": {
                "destination_position": "bottom",
                "train_type_position": "bottom",
                "metadata_order": "train_type_first",
                "train_upper_row_height": "18.5",
                "train_lower_row_height": "24",
            }
        }
    }
    config = routes._display_config_from_settings(saved_settings)

    assert config.destination_position == "bottom"
    assert config.train_type_position == "bottom"
    assert config.metadata_order == "train_type_first"
    assert config.train_upper_row_height == 18.5
    assert config.train_lower_row_height == 24.0

    export_config = routes._display_config_from_settings(saved_settings)
    assert export_config.destination_position == "bottom"
    assert export_config.train_type_position == "bottom"
    assert export_config.metadata_order == "train_type_first"
    assert export_config.train_upper_row_height == 18.5
    assert export_config.train_lower_row_height == 24.0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("destination_font_mode", "independent"),
        ("destination_font_mode", "train_type"),
        ("train_type_font_mode", "independent"),
        ("train_type_font_mode", "destination"),
        ("minute_font_mode", "independent"),
        ("minute_font_mode", "destination"),
        ("minute_font_mode", "train_type"),
    ],
)
def test_display_config_restores_entry_font_modes(key: str, value: str) -> None:
    config = routes._display_config_from_settings(
        {"display_settings": {"train": {key: value}}}
    )
    assert getattr(config, key) == value


@pytest.mark.parametrize(
    "invalid_value",
    ["unknown", None, [], 1],
)
def test_display_config_invalid_entry_font_modes_default_to_independent(
    invalid_value: object,
) -> None:
    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "train": {
                    "destination_font_mode": invalid_value,
                    "train_type_font_mode": invalid_value,
                    "minute_font_mode": invalid_value,
                }
            }
        }
    )
    assert config.destination_font_mode == "independent"
    assert config.train_type_font_mode == "independent"
    assert config.minute_font_mode == "independent"


def test_display_config_restores_individual_entry_fonts() -> None:
    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "train": {
                    "destination_font_name": "Destination Font",
                    "destination_font_size": "8",
                    "destination_font_color": "#112233",
                    "train_type_font_name": "Train Type Font",
                    "train_type_font_size": "12",
                    "train_type_font_color": "#445566",
                    "minute_font_color": "#778899",
                }
            }
        }
    )

    assert config.destination_font_name == "Destination Font"
    assert config.destination_font_size == 8
    assert config.destination_font_color == "112233"
    assert config.train_type_font_name == "Train Type Font"
    assert config.train_type_font_size == 12
    assert config.train_type_font_color == "445566"
    assert config.minute_font_color == "778899"


def test_display_config_minute_font_color_falls_back_to_legacy_mode() -> None:
    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "legend": {"font_color": "ABCDEF"},
                "train": {
                    "minute_color_mode": "legend",
                    "minute_font_color": "",
                },
            }
        }
    )
    assert config.minute_font_color is None
    assert config.minute_color_mode == "legend"
    assert config.get_entry_font_settings("minute", 0)[2] == "ABCDEF"

    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "train": {
                    "minute_color_mode": "custom",
                    "train_font_color": "123456",
                    "minute_font_color": "",
                },
            }
        }
    )
    assert config.minute_font_color is None
    assert config.minute_color_mode == "custom"
    assert config.get_entry_font_settings("minute", 0)[2] == "123456"


def test_display_config_train_column_width_defaults_and_saved_value() -> None:
    defaults = TimetableDisplayConfig()
    assert defaults.train_column_width == 7.0
    assert routes._display_config_from_settings({}).train_column_width == 7.0

    config = routes._display_config_from_settings(
        {"display_settings": {"train": {"train_column_width": "10.5"}}}
    )
    assert config.train_column_width == 10.5


@pytest.mark.parametrize(
    "value",
    ["not-a-number", "NaN", "Infinity", "-Infinity", "0.5", "50.5", "1.25", ""],
)
def test_display_config_invalid_train_column_width_uses_default(
    value: str,
) -> None:
    config = routes._display_config_from_settings(
        {"display_settings": {"train": {"train_column_width": value}}}
    )
    assert config.train_column_width == 7.0


def test_timetable_layout_uses_resolved_entry_font_modes() -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    config = TimetableDisplayConfig(
        destination_font_name="Destination Font",
        destination_font_size=8,
        destination_font_color="111111",
        train_type_font_name="Train Type Font",
        train_type_font_size=12,
        train_type_font_color="222222",
        minute_font_name="Minute Font",
        minute_font_size=10,
        minute_font_color="333333",
        train_type_font_mode="destination",
        minute_font_mode="train_type",
    )

    layout = routes._build_timetable_layout(timetable, config)
    rows = layout["down"][0]["entries"][0]["rows"]
    items = {item["kind"]: item for row in rows for item in row}

    assert (
        items["train_type"]["font_name"],
        items["train_type"]["font_size"],
        items["train_type"]["font_color"],
    ) == ("Destination Font", 8, "111111")
    assert (
        items["minute"]["font_name"],
        items["minute"]["font_size"],
        items["minute"]["font_color"],
    ) == ("Destination Font", 8, "111111")


def test_timetable_layout_applies_independent_entry_fonts_and_type_color() -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    config = TimetableDisplayConfig(
        train_type_colors={0: "ABCDEF"},
        destination_font_name="Destination Font",
        destination_font_size=8,
        destination_font_color="111111",
        train_type_font_name="Train Type Font",
        train_type_font_size=12,
        train_type_font_color="222222",
        minute_font_name="Minute Font",
        minute_font_size=10,
        minute_font_color="333333",
    )

    layout = routes._build_timetable_layout(timetable, config)
    rows = layout["down"][0]["entries"][0]["rows"]
    items = {item["kind"]: item for row in rows for item in row}

    assert (
        items["destination"]["font_name"],
        items["destination"]["font_size"],
        items["destination"]["font_color"],
    ) == ("Destination Font", 8, "ABCDEF")
    assert (
        items["train_type"]["font_name"],
        items["train_type"]["font_size"],
        items["train_type"]["font_color"],
    ) == ("Train Type Font", 12, "ABCDEF")
    assert (
        items["minute"]["font_name"],
        items["minute"]["font_size"],
        items["minute"]["font_color"],
    ) == ("Minute Font", 10, "ABCDEF")


def test_timetable_layout_builds_top_metadata_in_configured_order() -> None:
    timetable = _layout_timetable(
        down_entries=[_layout_entry()],
    )
    config = TimetableDisplayConfig(
        destination_position="top",
        train_type_position="top",
        metadata_order="train_type_first",
        use_train_type_short_name=True,
    )

    layout_data = routes._build_timetable_layout(timetable, config)
    entry_rows = _hour_layout(layout_data, "down")["entries"][0]["rows"]

    assert entry_rows == [
        [
            {
                "kind": "train_type",
                "value": "Exp",
                "full_name": "Express",
                "short_name": "Exp",
            },
            {"kind": "destination", "value": "D0"},
        ],
        [{"kind": "minute", "value": 7}],
    ]


def test_timetable_layout_builds_bottom_metadata_in_configured_order() -> None:
    timetable = _layout_timetable(
        up_entries=[_layout_entry()],
    )
    config = TimetableDisplayConfig(
        destination_position="bottom",
        train_type_position="bottom",
        metadata_order="train_type_first",
    )

    layout_data = routes._build_timetable_layout(timetable, config)
    entry_rows = _hour_layout(layout_data, "up")["entries"][0]["rows"]

    assert entry_rows == [
        [],
        [
            {
                "kind": "train_type",
                "value": "Express",
                "full_name": "Express",
                "short_name": "Exp",
            },
            {"kind": "destination", "value": "D0"},
        ],
        [{"kind": "minute", "value": 7}],
    ]


def test_timetable_layout_uses_existing_destination_and_type_visibility() -> None:
    timetable = _layout_timetable(
        down_entries=[
            _layout_entry(no_mark=True),
            _layout_entry(index=1),
        ],
    )
    config = TimetableDisplayConfig(
        train_type_column_visible={0: False},
    )

    layout_data = routes._build_timetable_layout(timetable, config)
    entries = _hour_layout(layout_data, "down")["entries"]

    assert entries[0]["rows"] == [[], [{"kind": "minute", "value": 7}]]
    assert entries[1]["rows"] == [
        [{"kind": "destination", "value": "D1"}],
        [{"kind": "minute", "value": 8}],
    ]


def test_timetable_layout_shares_maximum_row_count_between_directions() -> None:
    timetable = _layout_timetable(
        down_entries=[_layout_entry(no_mark=True)],
        up_entries=[_layout_entry()],
    )
    config = TimetableDisplayConfig(
        destination_position="bottom",
        train_type_position="top",
        train_type_column_visible={0: False},
    )

    layout_data = routes._build_timetable_layout(timetable, config)

    assert _hour_layout(layout_data, "down")["entries"][0]["rows"] == [
        [],
        [{"kind": "minute", "value": 7}],
    ]
    assert _hour_layout(layout_data, "down")["row_count"] == 3
    assert _hour_layout(layout_data, "up")["row_count"] == 3


@pytest.mark.parametrize(
    ("destination_position", "train_type_position", "expected_row_count"),
    [
        ("top", "top", 2),
        ("top", "bottom", 3),
    ],
)
def test_timetable_layout_uses_windows_empty_hour_row_count(
    destination_position: str,
    train_type_position: str,
    expected_row_count: int,
) -> None:
    timetable = _layout_timetable()
    config = TimetableDisplayConfig(
        destination_position=destination_position,
        train_type_position=train_type_position,
    )

    layout_data = routes._build_timetable_layout(timetable, config)

    assert _hour_layout(layout_data, "down")["row_count"] == expected_row_count
    assert _hour_layout(layout_data, "up")["row_count"] == expected_row_count


def test_timetable_layout_includes_configured_row_heights() -> None:
    timetable = _layout_timetable(up_entries=[_layout_entry()])
    config = TimetableDisplayConfig(
        destination_position="bottom",
        train_type_position="top",
        train_upper_row_height=13.5,
        train_lower_row_height=21.5,
    )

    layout_data = routes._build_timetable_layout(timetable, config)

    assert _hour_layout(layout_data, "up")["row_heights"] == [13.5, 18.0, 21.5]


def test_timetable_layout_uses_cell_visibility_not_legend_visibility() -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    config = TimetableDisplayConfig(
        train_type_visible={0: False},
        train_type_column_visible={0: True},
    )

    layout_data = routes._build_timetable_layout(timetable, config)
    rows = _hour_layout(layout_data, "down")["entries"][0]["rows"]

    assert rows[0] == [
        {"kind": "destination", "value": "D0"},
        {
            "kind": "train_type",
            "value": "Express",
            "full_name": "Express",
            "short_name": "Exp",
        },
    ]


def test_render_page_preserves_existing_context_and_adds_timetable_layout(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "layout-context-file"
    captured_context = {}
    railway_id = _register_railway(
        parsed_railway,
        file_key,
        session_id="layout-context-session",
    )
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: {},
    )

    def capture_template_response(*, request, name, context):
        captured_context.update(context)
        return object()

    monkeypatch.setattr(
        routes.templates,
        "TemplateResponse",
        capture_template_response,
    )

    routes._render_page(
        request=None,
        session_id="layout-context-session",
        railway_id=railway_id,
        station_index=parsed_railway.stations[0].index,
    )

    assert "timetable" in captured_context
    assert "railway" in captured_context
    assert "train_display_settings" in captured_context
    assert "timetable_layout" in captured_context
    assert set(captured_context["timetable_layout"]) == {"down", "up"}


def _direction_timetable_html(html: str, direction: str) -> str:
    section = re.search(
        rf'<section class="direction">(?:(?!</section>).)*?'
        rf'data-direction="{direction}"(?:(?!</section>).)*?</section>',
        html,
        re.DOTALL,
    )
    assert section is not None
    timetable = re.search(
        r'<table class="station-timetable">.*?</table>',
        section.group(),
        re.DOTALL,
    )
    assert timetable is not None
    return timetable.group()


def test_timetable_layout_renders_default_rows_and_train_type_names(
    monkeypatch,
    parsed_railway,
) -> None:
    timetable = _layout_timetable(
        down_entries=[_layout_entry()],
        up_entries=[_layout_entry()],
    )

    html = _render_layout_page(monkeypatch, parsed_railway, timetable)

    for direction in ("down", "up"):
        table = _direction_timetable_html(html, direction)
        rows = re.findall(r'<tr\b([^>]*)>(.*?)</tr>', table, re.DOTALL)
        assert len(rows) == 2
        assert all('data-hour-row-count="2"' in attrs for attrs, _ in rows)
        assert 'rowspan="2"' in table
        assert "--train-row-height: 18.0pt;" in rows[0][0]
        assert "--train-row-height: 20.0pt;" in rows[1][0]
        assert 'data-full-name="Express"' in table
        assert 'data-short-name="Exp"' in table
        assert "07" in table


@pytest.mark.parametrize(
    ("destination_position", "train_type_position", "expected_kinds"),
    [
        ("top", "bottom", ["metadata", "minute", "metadata"]),
        ("bottom", "top", ["metadata", "minute", "metadata"]),
    ],
)
def test_timetable_layout_renders_separated_metadata_around_minute(
    monkeypatch,
    parsed_railway,
    destination_position: str,
    train_type_position: str,
    expected_kinds: list[str],
) -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={
            "destination_position": destination_position,
            "train_type_position": train_type_position,
        },
    )
    table = _direction_timetable_html(html, "down")
    rows = re.findall(r'<tr\b([^>]*)>(.*?)</tr>', table, re.DOTALL)

    assert len(rows) == 3
    assert 'rowspan="3"' in table
    assert [
        re.search(r'data-row-kind="([^"]+)"', body).group(1)
        for _, body in rows
    ] == expected_kinds
    assert 'class="minute-cell"' in rows[1][1]
    assert 'data-hour-row-index="0"' in rows[0][0]
    assert 'data-hour-row-index="2"' in rows[2][0]
    if destination_position == "top":
        assert 'class="destination"' in rows[0][1]
        assert 'class="train-type"' in rows[2][1]
    else:
        assert 'class="train-type"' in rows[0][1]
        assert 'class="destination"' in rows[2][1]


def test_timetable_layout_omits_hidden_destination_and_train_type(
    monkeypatch,
    parsed_railway,
) -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={"show_destination": False},
        train_type_column_visible={"0": False},
    )
    table = _direction_timetable_html(html, "down")

    assert 'class="destination"' not in table
    assert 'class="train-type"' not in table
    assert "Express" not in table
    assert "D0" not in table
    assert 'data-row-kind="minute"' in table


def test_timetable_layout_preserves_metadata_order_within_a_cell(
    monkeypatch,
    parsed_railway,
) -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={"metadata_order": "train_type_first"},
    )
    table = _direction_timetable_html(html, "down")
    metadata_cell = re.search(
        r'<td\b(?=[^>]*data-row-kind="metadata")[^>]*>(.*?)</td>',
        table,
        re.DOTALL,
    )

    assert metadata_cell is not None
    assert metadata_cell.group(1).index('class="train-type"') < (
        metadata_cell.group(1).index('class="destination"')
    )


def test_timetable_layout_renders_shared_rows_padding_and_empty_columns(
    monkeypatch,
    parsed_railway,
) -> None:
    base_timetable = _layout_timetable(
        down_entries=[_layout_entry(no_mark=True)],
        up_entries=[_layout_entry(), _layout_entry(index=1)],
    )
    timetable = StationTimetable(
        station_name=base_timetable.station_name,
        down=[*base_timetable.down, TimetableHour(5, [])],
        up=base_timetable.up,
        train_types=base_timetable.train_types,
    )
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={
            "destination_position": "bottom",
            "train_type_position": "top",
        },
        train_type_column_visible={"0": False},
    )

    down_table = _direction_timetable_html(html, "down")
    up_table = _direction_timetable_html(html, "up")
    down_rows = re.findall(
        r'<tr\b([^>]*)>(.*?)</tr>',
        down_table,
        re.DOTALL,
    )
    up_rows = re.findall(
        r'<tr\b([^>]*)>(.*?)</tr>',
        up_table,
        re.DOTALL,
    )
    assert len(down_rows) == 6
    assert len(up_rows) == 3
    assert all('data-hour-row-count="3"' in attrs for attrs, _ in down_rows)
    assert all('data-hour-row-count="3"' in attrs for attrs, _ in up_rows)
    assert 'rowspan="3"' in down_table
    assert 'rowspan="3"' in up_table
    assert len(re.findall(r'<col class="train-column">', down_table)) == 1
    assert len(re.findall(r'<col class="train-column">', up_table)) == 2
    down_hour_rows = [
        row for row in down_rows if 'data-hour="4"' in row[1]
    ]
    empty_hour_rows = [
        row for row in down_rows if 'data-hour="5"' in row[1]
    ]
    assert len(down_hour_rows) == 3
    assert len(empty_hour_rows) == 3
    assert all(
        len(re.findall(r'<td\b', body)) == 1
        for _, body in down_hour_rows
    )
    assert all(
        len(re.findall(r'<td\b', body)) == 2
        for _, body in up_rows
    )
    assert 'data-row-kind="spacer"' in down_hour_rows[2][1]
    assert re.search(
        r'<td\b(?=[^>]*class="train-info-cell")'
        r'(?=[^>]*data-row-kind="spacer")'
        r'(?=[^>]*data-direction="down")'
        r'(?=[^>]*data-hour="4")'
        r'(?=[^>]*data-train-type-index="0")[^>]*>',
        down_hour_rows[2][1],
    )
    assert re.search(
        r'<td\b(?=[^>]*data-direction="down")'
        r'(?=[^>]*data-hour="4")'
        r'(?=[^>]*data-train-type-index="0")[^>]*>',
        down_hour_rows[0][1],
    )
    train_cells = re.findall(r'<td\b([^>]*)>', down_hour_rows[0][1])
    assert all('data-direction="down"' in attrs for attrs in train_cells)
    assert all('data-hour="4"' in attrs for attrs in train_cells)
    assert all('data-train-type-index="0"' in attrs for attrs in train_cells)

    blank_cells = re.findall(r'<td\b([^>]*)>', empty_hour_rows[0][1])
    assert all('data-direction="down"' in attrs for attrs in blank_cells)
    assert all('data-hour="5"' in attrs for attrs in blank_cells)
    assert all("data-train-type-index" not in attrs for attrs in blank_cells)


def test_timetable_layout_renders_empty_hours_and_destination_aliases(
    monkeypatch,
    parsed_railway,
) -> None:
    empty_timetable = _layout_timetable()
    empty_html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        empty_timetable,
        train_settings={
            "destination_position": "bottom",
            "train_type_position": "top",
        },
    )
    empty_table = _direction_timetable_html(empty_html, "down")
    empty_rows = re.findall(r'<tr\b([^>]*)>(.*?)</tr>', empty_table, re.DOTALL)
    assert len(empty_rows) == 3
    assert 'rowspan="3"' in empty_table
    assert all('data-row-kind="spacer"' in body for _, body in empty_rows)

    aliased_timetable = _layout_timetable(
        down_entries=[
            _layout_entry(no_mark=True),
            _layout_entry(index=1),
        ],
    )
    aliased_html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        aliased_timetable,
    )
    aliased_table = _direction_timetable_html(aliased_html, "down")
    metadata_cells = re.findall(
        r'<td\b([^>]*)>(.*?)</td>',
        aliased_table,
        re.DOTALL,
    )
    no_mark_cell = next(
        body
        for attrs, body in metadata_cells
        if 'data-train-type-index="0"' in attrs
        and "train-info-cell" in attrs
    )
    assert 'class="destination"' not in no_mark_cell
    assert ">D1</span>" in aliased_table
    assert re.search(r'class="minute"[^>]*>08</span></td>', aliased_table)


def test_timetable_layout_renders_configured_pt_heights_and_save_notice(
    monkeypatch,
    parsed_railway,
) -> None:
    timetable = _layout_timetable(down_entries=[_layout_entry()])
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={
            "destination_position": "bottom",
            "train_type_position": "top",
            "train_upper_row_height": 13.5,
            "train_lower_row_height": 24.5,
        },
    )
    table = _direction_timetable_html(html, "down")
    rows = re.findall(r'<tr\b([^>]*)>(.*?)</tr>', table, re.DOTALL)

    assert "--train-row-height: 13.5pt;" in rows[0][0]
    assert "--train-row-height: 18.0pt;" in rows[1][0]
    assert "--train-row-height: 24.5pt;" in rows[2][0]
    assert "変更は保存後、プレビューに反映されます" in html


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("destination_position", "middle"),
        ("train_type_position", "middle"),
        ("metadata_order", "minute_first"),
        ("train_upper_row_height", "not-a-number"),
        ("train_upper_row_height", "0.5"),
        ("train_upper_row_height", "100.5"),
        ("train_upper_row_height", "1.25"),
        ("train_upper_row_height", "NaN"),
        ("train_upper_row_height", "Infinity"),
        ("train_lower_row_height", "-Infinity"),
    ],
)
def test_display_config_invalid_train_layout_values_use_model_defaults(
    key: str,
    value: str,
) -> None:
    defaults = TimetableDisplayConfig()
    config = routes._display_config_from_settings(
        {"display_settings": {"train": {key: value}}}
    )

    assert getattr(config, key) == getattr(defaults, key)


def test_display_config_preserves_empty_direction_header_text() -> None:
    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "header": {
                    "up_header_text": "",
                    "down_header_text": "南行",
                }
            }
        }
    )

    assert config.up_header_text == ""
    assert config.down_header_text == "南行"


def test_display_config_preserves_disabled_common_header_fill() -> None:
    config = routes._display_config_from_settings(
        {
            "display_settings": {
                "header": {
                    "fill": None,
                }
            }
        }
    )

    assert config.header_fill is None


@pytest.mark.parametrize(
    ("up_fill", "down_fill", "common_fill", "expected_up", "expected_down"),
    [
        ("A1B2C3", "D4E5F6", "102030", "A1B2C3", "D4E5F6"),
        ("A1B2C3", None, "102030", "A1B2C3", "102030"),
        (None, "D4E5F6", "102030", "102030", "D4E5F6"),
        (None, None, "102030", "102030", "102030"),
    ],
)
def test_settings_render_direction_header_fills(
    parsed_railway,
    monkeypatch,
    up_fill: str | None,
    down_fill: str | None,
    common_fill: str,
    expected_up: str,
    expected_down: str,
) -> None:
    file_key = "header-fill-file"
    saved_settings = {
        "display_settings": {
            "header": {
                "fill": common_fill,
                "up_fill": up_fill,
                "down_fill": down_fill,
            }
        }
    }
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    form_data = {
        "railway_id": railway_id,
        "station_index": str(parsed_railway.stations[0].index),
        "up_header_fill": f"#{up_fill or common_fill or 'D9EAD3'}",
        "down_header_fill": f"#{down_fill or common_fill or 'D9EAD3'}",
    }
    if common_fill:
        form_data["header_fill_enabled"] = "true"
        form_data["header_fill"] = f"#{common_fill}"
    if up_fill:
        form_data["up_header_fill_enabled"] = "true"
    if down_fill:
        form_data["down_header_fill_enabled"] = "true"

    response = _test_client().post("/settings", data=form_data)

    assert response.status_code == 200
    for direction, expected_fill in (
        ("up", expected_up),
        ("down", expected_down),
    ):
        match = re.search(
            rf'<h3\b(?=[^>]*data-direction="{direction}")[^>]*>.*?</h3>',
            response.text,
            re.DOTALL,
        )
        assert match is not None
        assert f"background-color: #{expected_fill};" in match.group()


def test_excel_export_downloads_selected_station(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "export-test-file"
    saved_settings = {
        "display_settings": {
            "header": {
                "up_header_text": "北行",
                "down_header_text": "南行",
            },
            "train": {"show_destination": True},
        }
    }
    saved_settings["station_aliases"] = {
        station.name: f"ExcelAlias{station.index}"
        for station in parsed_railway.stations
    }
    original_station_values = [
        (station.short_name, station.is_no_mark)
        for station in parsed_railway.stations
    ]
    original_diagrams = parsed_railway.diagrams
    original_stop_station_refs = [
        (stop_time, stop_time.station)
        for diagram in parsed_railway.diagrams
        for train in diagram.trains
        for stop_time in train.stop_times
    ]
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: deepcopy(saved_settings),
    )
    monkeypatch.setattr(
        routes,
        "save_station_settings",
        lambda **_kwargs: None,
    )
    exported_timetables = []
    export_timetable = routes.export_station_timetable

    def capture_export(timetable, output_path, display_config) -> None:
        exported_timetables.append((timetable, display_config))
        export_timetable(timetable, output_path, display_config)

    monkeypatch.setattr(
        routes,
        "export_station_timetable",
        capture_export,
    )

    response = _test_client().post(
        "/export/excel",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument"
    )
    workbook = load_workbook(BytesIO(response.content))
    assert workbook.active.title == parsed_railway.stations[0].name
    header_values = [
        cell.value
        for cell in workbook.active[3]
    ]
    assert "北行" in header_values
    assert "南行" in header_values
    assert (
        f"{parsed_railway.stations[0].name}駅 時刻表"
        in [cell.value for row in workbook.active for cell in row]
    )
    exported_entries = [
        entry
        for hour in exported_timetables[0][0].down
        for entry in hour.entries
    ]
    assert exported_entries
    assert all(
        entry.destination.short_name
        == f"ExcelAlias{entry.destination.index}"
        for entry in exported_entries
    )
    assert exported_timetables[0][1].show_destination is True
    with ZipFile(BytesIO(response.content)) as archive:
        assert b"ExcelAlias" in archive.read("xl/worksheets/sheet1.xml")
    assert [
        (station.short_name, station.is_no_mark)
        for station in parsed_railway.stations
    ] == original_station_values
    assert parsed_railway.diagrams is original_diagrams
    assert all(
        stop_time.station is original_station
        for stop_time, original_station in original_stop_station_refs
    )


def test_upload_selects_first_station_and_renders_web_controls() -> None:
    sample_path = (
        Path(__file__).resolve().parents[2]
        / "examples"
        / "解析用.oud2"
    )
    with sample_path.open("rb") as sample_file:
        response = _test_client().post(
            "/",
            files={
                "file": (
                    sample_path.name,
                    sample_file,
                    "application/octet-stream",
                )
            },
        )

    assert response.status_code == 200
    assert "timetable-panel" in response.text
    assert "A駅 時刻表" in response.text
    assert 'id="export-png"' in response.text
    assert 'name="header_font_name"' in response.text
    assert 'value="#FAFAFA"' in response.text
    assert 'name="up_header_fill"' in response.text
    assert 'name="down_header_fill"' in response.text
    assert 'name="up_header_text"' in response.text
    assert 'name="down_header_text"' in response.text
    assert 'value="上り"' in response.text
    assert 'value="下り"' in response.text
    assert 'value="#D9EAD3"' in response.text
    assert 'name="hour_font_name"' in response.text
    assert 'name="show_destination_legend"' in response.text


def test_missing_expired_and_foreign_ids_share_the_same_error(
    monkeypatch,
) -> None:
    current_time = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    store = RailwayStore(clock=lambda: current_time[0])
    expired_id = store.register(Railway("Expired"), "expired", "owner")
    current_time[0] += RAILWAY_TTL
    foreign_id = store.register(Railway("Foreign"), "foreign", "owner")
    monkeypatch.setattr(routes, "railway_store", store)

    railway_ids = ("missing-id", expired_id, foreign_id)
    paths = ("/station", "/settings", "/export/excel")
    observed_errors = []
    expected_error = (
        "ファイルの有効期限が切れました。もう一度アップロードしてください"
    )

    for path in paths:
        for railway_id in railway_ids:
            response = _test_client("requester").post(
                path,
                data={
                    "railway_id": railway_id,
                    "station_index": "0",
                },
            )
            assert response.status_code == 200
            match = re.search(
                r'<section class="message error">\s*<h2>エラー</h2>\s*'
                r"<p>(.*?)</p>",
                response.text,
                re.DOTALL,
            )
            assert match is not None
            observed_errors.append(match.group(1))

    assert observed_errors == [expected_error] * len(paths) * len(railway_ids)


def test_upload_accepts_file_at_size_limit(monkeypatch) -> None:
    def load_railway(path: Path) -> Railway:
        assert path.stat().st_size == MAX_UPLOAD_BYTES
        return Railway("Upload", stations=[Station(0, "A")])

    monkeypatch.setattr(routes, "load_oud2", load_railway)
    monkeypatch.setattr(routes, "load_station_settings", lambda *_args: {})

    response = _test_client().post(
        "/",
        files={
            "file": (
                "limit.oud2",
                BytesIO(b"x" * MAX_UPLOAD_BYTES),
                "application/octet-stream",
            )
        },
    )

    assert response.status_code == 200
    assert "A駅" in response.text
    assert len(routes.railway_store._entries) == 1


def test_upload_rejects_oversized_file_before_parse_and_cleans_up(
    monkeypatch,
) -> None:
    temporary_paths = []
    closed_files = []
    create_temp_file = routes.NamedTemporaryFile
    close_upload = StarletteUploadFile.close

    def capture_temp_file(*args, **kwargs):
        temp_file = create_temp_file(*args, **kwargs)
        temporary_paths.append(Path(temp_file.name))
        return temp_file

    async def capture_close(upload_file):
        closed_files.append(upload_file)
        await close_upload(upload_file)

    monkeypatch.setattr(routes, "NamedTemporaryFile", capture_temp_file)
    monkeypatch.setattr(StarletteUploadFile, "close", capture_close)
    monkeypatch.setattr(
        routes,
        "load_oud2",
        lambda *_args: pytest.fail("oversized upload must not be parsed"),
    )

    response = _test_client().post(
        "/",
        files={
            "file": (
                "too-large.oud2",
                BytesIO(b"x" * (MAX_UPLOAD_BYTES + 1)),
                "application/octet-stream",
            )
        },
    )

    assert response.status_code == 200
    assert "アップロードできるファイルサイズは10MiBまでです。" in response.text
    assert not routes.railway_store._entries
    assert temporary_paths
    assert all(not path.exists() for path in temporary_paths)
    assert closed_files


def test_web_preview_places_up_left_and_down_right_with_matching_data(
    parsed_railway,
) -> None:
    sample_path = (
        Path(__file__).resolve().parents[2]
        / "examples"
        / "解析用.oud2"
    )
    expected_timetable = generate_station_timetable(
        parsed_railway,
        parsed_railway.stations[0],
    )

    with sample_path.open("rb") as sample_file:
        response = _test_client().post(
            "/",
            files={
                "file": (
                    sample_path.name,
                    sample_file,
                    "application/octet-stream",
                )
            },
        )

    assert response.status_code == 200
    direction_sections = re.findall(
        r'<section class="direction">(.*?)</section>',
        response.text,
        re.DOTALL,
    )
    assert [
        re.search(r'data-direction="([^"]+)"', section).group(1)
        for section in direction_sections
    ] == ["up", "down"]

    for direction, hours in (
        ("up", expected_timetable.up),
        ("down", expected_timetable.down),
    ):
        section = next(
            section
            for section in direction_sections
            if f'data-direction="{direction}"' in section
        )
        assert hours
        for hour in hours:
            assert str(hour.hour) in section
            for entry in hour.entries:
                assert f"{entry.minute:02d}" in section
                assert entry.train_type.name in section
                if not entry.destination.is_no_mark:
                    assert entry.destination.display_name in section


def test_hour_column_mode_defaults_and_invalid_saved_value_fall_back() -> None:
    default_config = routes._display_config_from_settings({})
    assert default_config.hour_column_mode == "separate"
    for invalid_value in ("unknown", None, [], 1):
        config = routes._display_config_from_settings(
            {"display_settings": {"hour_column_mode": invalid_value}}
        )
        assert config.hour_column_mode == "separate"


def test_hour_column_mode_is_saved_and_restored(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "hour-column-mode-file"
    saved_settings = {}
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "hour_column_mode": "center",
        },
    )

    assert response.status_code == 200
    assert saved_settings["display_settings"]["hour_column_mode"] == "center"
    restored_config = routes._display_config_from_settings(saved_settings)
    assert restored_config.hour_column_mode == "center"
    assert 'name="hour_column_mode"' in response.text
    assert '<option value="center" selected>中央</option>' in response.text
    assert "変更は保存後、プレビューに反映されます。" in response.text
    assert "画面幅が900px以下" in response.text


def test_center_hour_grid_renders_shared_explicit_rows_and_fallback_cells(
    monkeypatch,
    parsed_railway,
) -> None:
    timetable = StationTimetable(
        station_name="Center",
        down=[TimetableHour(5, [_layout_entry()])],
        up=[
            TimetableHour(
                4,
                [
                    _layout_entry(no_mark=True),
                    _layout_entry(no_mark=True, index=1),
                ],
            ),
            TimetableHour(6, []),
        ],
        train_types=[TrainType(0, "Express", "Exp")],
    )
    html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={
            "destination_position": "bottom",
            "train_type_position": "top",
            "use_train_type_short_name": True,
        },
        hour_column_mode="center",
    )

    assert html.index('data-direction="up"') < html.index(
        "central-hour-header"
    ) < html.index('data-direction="down"')
    assert re.search(
        r'class="hour-cell center-hour-cell"\s+'
        r'data-hour="4"\s+data-hour-row-count="2"\s+'
        r'style="grid-row: 3 / span 2;',
        html,
    )
    assert re.search(
        r'class="hour-cell center-hour-cell"\s+'
        r'data-hour="5"\s+data-hour-row-count="3"\s+'
        r'style="grid-row: 5 / span 3;',
        html,
    )
    assert re.search(
        r'class="hour-cell center-hour-cell"\s+'
        r'data-hour="6"\s+data-hour-row-count="3"\s+'
        r'style="grid-row: 8 / span 3;',
        html,
    )
    assert html.count("class=\"hour-cell narrow-hour-cell\"") == 3
    assert (
        "grid-template-columns: repeat(2, 72.0px) 44px repeat(1, 72.0px);"
        in html
    )
    assert re.search(
        r'data-direction="up"\s+data-hour="4"\s+'
        r'data-train-type-index="0"\s+data-hour-row-index="0"\s+'
        r'data-hour-row-count="2"\s+style="grid-row: 3; '
        r'grid-column: 1;',
        html,
    )
    assert re.search(
        r'data-direction="down"\s+data-hour="5"\s+'
        r'data-train-type-index="0"\s+data-hour-row-index="2"\s+'
        r'data-hour-row-count="3"\s+style="grid-row: 7; '
        r'grid-column: 4;',
        html,
    )
    center_grid_cells = re.findall(
        r'<div\s+class="hour-grid-cell\b[^>]*>',
        html,
    )
    assert center_grid_cells
    assert all("grid-row:" in cell for cell in center_grid_cells)
    assert all("grid-column:" in cell for cell in center_grid_cells)
    hour_four_up_cells = re.findall(
        r'<div\b([^>]*)>(.*?)</div>',
        html,
        re.DOTALL,
    )
    hour_four_up_cells = [
        body
        for attrs, body in hour_four_up_cells
        if 'data-direction="up"' in attrs and 'data-hour="4"' in attrs
    ]
    assert hour_four_up_cells
    assert all("Destination 0" not in body for body in hour_four_up_cells)
    blank_up_cells = re.findall(
        r'<div\b([^>]*)>',
        html,
    )
    assert any(
        'data-direction="up"' in attrs
        and 'data-hour="5"' in attrs
        and 'data-train-type-index=' not in attrs
        for attrs in blank_up_cells
    )
    assert "07" in html
    assert "Exp" in html
    assert 'data-full-name="Express" data-short-name="Exp"' in html


def test_excel_export_receives_saved_center_hour_column_mode(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "center-export-file"
    saved_settings = {
        "display_settings": {
            "hour_column_mode": "center",
            "train": {
                "train_column_width": 10.5,
                "destination_font_name": "Saved Destination",
                "destination_font_size": 8,
                "destination_font_color": "112233",
                "train_type_font_name": "Saved Train Type",
                "train_type_font_size": 12,
                "train_type_font_color": "445566",
                "minute_font_color": "778899",
                "destination_font_mode": "train_type",
                "train_type_font_mode": "destination",
                "minute_font_mode": "train_type",
                "destination_position": "bottom",
                "train_type_position": "top",
                "metadata_order": "train_type_first",
                "train_upper_row_height": 16.5,
                "train_lower_row_height": 25.0,
            },
        }
    }
    exported_configs = []
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    def export_timetable(_timetable, output_path, display_config) -> None:
        exported_configs.append(display_config)
        output_path.write_bytes(b"xlsx-placeholder")

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    monkeypatch.setattr(routes, "export_station_timetable", export_timetable)
    response = _test_client().post(
        "/export/excel",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "hour_column_mode": "center",
        },
    )

    assert response.status_code == 200
    assert len(exported_configs) == 1
    assert exported_configs[0].hour_column_mode == "center"
    assert exported_configs[0].train_column_width == 10.5
    assert exported_configs[0].destination_font_name == "Saved Destination"
    assert exported_configs[0].destination_font_size == 8
    assert exported_configs[0].destination_font_color == "112233"
    assert exported_configs[0].train_type_font_name == "Saved Train Type"
    assert exported_configs[0].train_type_font_size == 12
    assert exported_configs[0].train_type_font_color == "445566"
    assert exported_configs[0].minute_font_color == "778899"
    assert exported_configs[0].destination_position == "bottom"
    assert exported_configs[0].train_type_position == "top"
    assert exported_configs[0].metadata_order == "train_type_first"
    assert exported_configs[0].destination_font_mode == "train_type"
    assert exported_configs[0].train_type_font_mode == "destination"
    assert exported_configs[0].minute_font_mode == "train_type"
    assert exported_configs[0].train_upper_row_height == 16.5
    assert exported_configs[0].train_lower_row_height == 25.0


@pytest.mark.parametrize(
    ("form_fonts", "existing_fonts", "expected_fonts"),
    [
        (
            {
                "metadata_font_name": "  Metadata Web Font  ",
                "minute_font_name": "  Minute Web Font  ",
            },
            {},
            {
                "metadata_font_name": "Metadata Web Font",
                "minute_font_name": "Minute Web Font",
            },
        ),
        (
            {
                "metadata_font_name": "   ",
                "minute_font_name": "",
            },
            {
                "metadata_font_name": "Existing Metadata Font",
                "minute_font_name": "Existing Minute Font",
            },
            {
                "metadata_font_name": "Existing Metadata Font",
                "minute_font_name": "Existing Minute Font",
            },
        ),
        (
            {},
            {
                "metadata_font_name": "Existing Metadata Font",
                "minute_font_name": "Existing Minute Font",
            },
            {
                "metadata_font_name": "Existing Metadata Font",
                "minute_font_name": "Existing Minute Font",
            },
        ),
        (
            {},
            {},
            {
                "metadata_font_name": "源ノ角ゴシック JP",
                "minute_font_name": "源ノ角ゴシック JP",
            },
        ),
    ],
)
def test_settings_save_and_render_train_font_names(
    parsed_railway,
    monkeypatch,
    form_fonts: dict[str, str],
    existing_fonts: dict[str, str],
    expected_fonts: dict[str, str],
) -> None:
    file_key = "train-font-file"
    saved_settings = {"display_settings": {"train": existing_fonts.copy()}}
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    form_data = {
        "railway_id": railway_id,
        "station_index": str(parsed_railway.stations[0].index),
        **form_fonts,
    }

    response = _test_client().post("/settings", data=form_data)

    assert response.status_code == 200
    train_settings = saved_settings["display_settings"]["train"]
    for key, expected in expected_fonts.items():
        assert train_settings[key] == expected
        assert re.search(
            rf'name="{key}"[^>]*value="{re.escape(expected)}"',
            response.text,
        )


def test_settings_save_and_render_individual_entry_fonts(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "individual-font-file"
    saved_settings = {"display_settings": {"train": {}}}
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "destination_font_name": "  Destination Font  ",
            "destination_font_size": "8",
            "destination_font_color": "#112233",
            "train_type_font_name": "  Train Type Font  ",
            "train_type_font_size": "12",
            "train_type_font_color": "#445566",
            "minute_font_color": "#778899",
        },
    )

    assert response.status_code == 200
    train_settings = saved_settings["display_settings"]["train"]
    assert train_settings["destination_font_name"] == "Destination Font"
    assert train_settings["destination_font_size"] == 8
    assert train_settings["destination_font_color"] == "112233"
    assert train_settings["train_type_font_name"] == "Train Type Font"
    assert train_settings["train_type_font_size"] == 12
    assert train_settings["train_type_font_color"] == "445566"
    assert train_settings["minute_font_color"] == "778899"

    for key in (
        "destination_font_name",
        "destination_font_size",
        "destination_font_color",
        "train_type_font_name",
        "train_type_font_size",
        "train_type_font_color",
        "minute_font_color",
    ):
        assert f'name="{key}"' in response.text
    assert "function resolveEntryFontSettings" in response.text
    assert "function applyEntryFontStyle" in response.text

    config = routes._display_config_from_settings(saved_settings)
    assert config.destination_font_name == "Destination Font"
    assert config.destination_font_size == 8
    assert config.destination_font_color == "112233"
    assert config.train_type_font_name == "Train Type Font"
    assert config.train_type_font_size == 12
    assert config.train_type_font_color == "445566"
    assert config.minute_font_color == "778899"


def test_settings_individual_fonts_preserve_missing_and_clear_empty(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "individual-font-clear-file"
    saved_settings = {
        "display_settings": {
            "train": {
                "destination_font_name": "Saved Destination",
                "destination_font_size": 9,
                "destination_font_color": "112233",
                "train_type_font_name": "Saved Train Type",
                "train_type_font_size": 11,
                "train_type_font_color": "445566",
                "minute_font_color": "778899",
            }
        }
    }
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "destination_font_name": "",
            "destination_font_size": "not-a-number",
            "destination_font_color": "",
            "train_type_font_size": "",
            "train_type_font_color": "not-a-color",
            "minute_font_color": "",
        },
    )

    assert response.status_code == 200
    train_settings = saved_settings["display_settings"]["train"]
    assert train_settings["destination_font_name"] is None
    assert train_settings["destination_font_size"] == 9
    assert train_settings["destination_font_color"] is None
    assert train_settings["train_type_font_name"] == "Saved Train Type"
    assert train_settings["train_type_font_size"] is None
    assert train_settings["train_type_font_color"] == "445566"
    assert train_settings["minute_font_color"] is None

    config = routes._display_config_from_settings(saved_settings)
    assert config.destination_font_name is None
    assert config.destination_font_size == 9
    assert config.destination_font_color is None
    assert config.train_type_font_name == "Saved Train Type"
    assert config.train_type_font_size is None
    assert config.train_type_font_color == "445566"
    assert config.minute_font_color is None


@pytest.mark.parametrize(
    ("saved_train_settings", "submitted_fill", "expected_fill"),
    [
        (
            {
                "train_fill": "A1B2C3",
                "train_fill_enabled": False,
            },
            None,
            "A1B2C3",
        ),
        (
            {
                "train_fill": "A1B2C3",
                "train_fill_enabled": False,
            },
            "invalid-color",
            "A1B2C3",
        ),
        ({}, None, None),
    ],
)
def test_settings_save_train_fill_preserves_saved_color_or_none(
    parsed_railway,
    monkeypatch,
    saved_train_settings: dict,
    submitted_fill: str | None,
    expected_fill: str | None,
) -> None:
    file_key = "train-fill-save-file"
    saved_settings = {
        "display_settings": {"train": dict(saved_train_settings)},
    }
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda *_args: saved_settings,
    )
    monkeypatch.setattr(
        routes,
        "save_station_settings",
        lambda **kwargs: saved_settings.update(kwargs),
    )

    form_data = {
        "railway_id": railway_id,
        "station_index": str(parsed_railway.stations[0].index),
    }
    if submitted_fill is not None:
        form_data["train_fill"] = submitted_fill

    response = _test_client().post("/settings", data=form_data)

    assert response.status_code == 200
    train_settings = saved_settings["display_settings"]["train"]
    assert train_settings["train_fill"] == expected_fill
    assert train_settings["train_fill_enabled"] is False


def test_settings_save_new_display_controls(
    parsed_railway,
    monkeypatch,
) -> None:

    file_key = "settings-test-file"
    saved_settings = {
        "legend_settings": {
            "show_station_legend": True,
        }
    }
    train_type_index = parsed_railway.train_types[0].index
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "header_font_name": "Web Header",
            "header_font_size": "15",
            "header_font_color": "#102030",
            "header_fill_enabled": "true",
            "header_fill": "#405060",
            "up_header_text": "仙台方面",
            "down_header_text": "",
            "up_header_fill_enabled": "true",
            "up_header_fill": "#A1B2C3",
            "hour_font_name": "Web Hour",
            "hour_font_size": "13",
            "hour_font_color": "#607080",
            "hour_fill_enabled": "true",
            "hour_fill": "#90A0B0",
            "label_font_name": "Legend Label",
            "label_font_size": "11",
            "label_font_color": "#112233",
            "label_fill": "#223344",
            "font_name": "Legend Items",
            "font_size": "12",
            "fill": "#334455",
            "legend_row_height": "31.5",
            "show_destination_legend": "true",
            f"train_type_legend_visible_{train_type_index}": "true",
            "legend_border_bottom_enabled": "true",
            "legend_border_bottom_color": "#445566",
            "legend_border_bottom_style": "double",
        },
    )

    assert response.status_code == 200
    assert "show_station_legend" not in saved_settings["legend_settings"]
    display_settings = saved_settings["display_settings"]
    assert display_settings["header"]["font_name"] == "Web Header"
    assert display_settings["header"]["font_color"] == "102030"
    assert display_settings["header"]["fill"] == "405060"
    assert display_settings["header"]["up_header_text"] == "仙台方面"
    assert display_settings["header"]["down_header_text"] == ""
    assert display_settings["header"]["up_fill"] == "A1B2C3"
    assert display_settings["header"]["down_fill"] is None
    up_checkbox = response.text.split(
        'id="up_header_fill_enabled"',
        1,
    )[1].split(">", 1)[0]
    down_checkbox = response.text.split(
        'id="down_header_fill_enabled"',
        1,
    )[1].split(">", 1)[0]
    assert "checked" in up_checkbox
    assert "checked" not in down_checkbox
    assert 'value="#A1B2C3"' in response.text
    assert re.search(r'name="up_header_text"[^>]*value="仙台方面"', response.text)
    assert re.search(r'name="down_header_text"[^>]*value=""', response.text)
    assert ">仙台方面</h3>" in response.text
    assert re.search(
        r'<h3\b(?=[^>]*data-direction="down")[^>]*></h3>',
        response.text,
    )
    assert display_settings["hour"]["font_size"] == 13
    assert display_settings["hour"]["fill"] == "90A0B0"
    assert display_settings["legend"]["label_font_name"] == "Legend Label"
    assert display_settings["legend"]["font_name"] == "Legend Items"
    assert display_settings["legend"]["row_height"] == 31.5
    assert display_settings["legend"]["show_destination_legend"] is True
    assert (
        display_settings["train_type_legend_visible"][
            str(train_type_index)
        ]
        is True
    )
    assert (
        display_settings["legend_border"]["bottom"]["style"]
        == "double"
    )
    train_settings = display_settings["train"]
    assert train_settings["destination_position"] == "top"
    assert train_settings["train_type_position"] == "top"
    assert train_settings["metadata_order"] == "destination_first"
    assert train_settings["train_upper_row_height"] == 18.0
    assert train_settings["train_lower_row_height"] == 20.0


def test_settings_save_and_restore_train_layout_settings(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "train-layout-file"
    saved_settings = {
        "display_settings": {
            "train": {
                "metadata_font_name": "Saved Metadata Font",
                "destination_font_mode": "independent",
                "train_type_font_mode": "destination",
                "minute_font_mode": "train_type",
                "destination_position": "top",
                "train_type_position": "top",
                "metadata_order": "destination_first",
                "train_upper_row_height": 18.0,
                "train_lower_row_height": 20.0,
            }
        }
    }
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "destination_position": "bottom",
            "train_type_position": "top",
            "metadata_order": "train_type_first",
            "destination_font_mode": "train_type",
            "train_type_font_mode": "invalid-mode",
            "train_upper_row_height": "12",
            "train_lower_row_height": "12.5",
        },
    )

    assert response.status_code == 200
    train_settings = saved_settings["display_settings"]["train"]
    assert train_settings["destination_position"] == "bottom"
    assert train_settings["train_type_position"] == "top"
    assert train_settings["metadata_order"] == "train_type_first"
    assert train_settings["destination_font_mode"] == "train_type"
    assert train_settings["train_type_font_mode"] == "destination"
    assert train_settings["minute_font_mode"] == "train_type"
    assert train_settings["train_upper_row_height"] == 12.0
    assert train_settings["train_lower_row_height"] == 12.5
    assert train_settings["metadata_font_name"] == "Saved Metadata Font"
    assert re.search(
        r'<option value="bottom" selected>下段</option>',
        response.text,
    )
    assert re.search(
        r'<option value="train_type_first" selected>',
        response.text,
    )
    assert re.search(
        r'<select id="minute_font_mode"[^>]*>.*?'
        r'<option value="train_type" selected>',
        response.text,
        re.DOTALL,
    )
    assert re.search(
        r'<select id="destination_font_mode"[^>]*>.*?'
        r'<option value="train_type" selected>',
        response.text,
        re.DOTALL,
    )
    assert re.search(
        r'<select id="train_type_font_mode"[^>]*>.*?'
        r'<option value="destination" selected>',
        response.text,
        re.DOTALL,
    )
    assert re.search(
        r'name="train_upper_row_height"[^>]*value="12.0"',
        response.text,
    )
    assert re.search(
        r'name="train_lower_row_height"[^>]*value="12.5"',
        response.text,
    )

    restored = routes._display_config_from_settings(saved_settings)
    assert restored.destination_position == "bottom"
    assert restored.train_type_position == "top"
    assert restored.metadata_order == "train_type_first"
    assert restored.destination_font_mode == "train_type"
    assert restored.train_type_font_mode == "destination"
    assert restored.minute_font_mode == "train_type"
    assert restored.train_upper_row_height == 12.0
    assert restored.train_lower_row_height == 12.5


def test_settings_missing_train_layout_fields_preserve_saved_values(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "train-layout-missing-file"
    saved_settings = {
        "display_settings": {
            "train": {
                "destination_position": "bottom",
                "train_type_position": "bottom",
                "metadata_order": "train_type_first",
                "train_upper_row_height": 17.5,
                "train_lower_row_height": 22.0,
            "train_column_width": 11.5,
            }
        }
    }
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "metadata_font_name": "Other train setting",
        },
    )

    assert response.status_code == 200
    train_settings = saved_settings["display_settings"]["train"]
    assert train_settings["destination_position"] == "bottom"
    assert train_settings["train_type_position"] == "bottom"
    assert train_settings["metadata_order"] == "train_type_first"
    assert train_settings["train_upper_row_height"] == 17.5
    assert train_settings["train_lower_row_height"] == 22.0
    assert train_settings["train_column_width"] == 11.5
    assert train_settings["metadata_font_name"] == "Other train setting"


@pytest.mark.parametrize(
    ("key", "invalid_value", "saved_value", "expected"),
    [
        ("destination_position", "sideways", "bottom", "bottom"),
        ("train_type_position", "middle", "bottom", "bottom"),
        (
            "metadata_order",
            "minute_first",
            "train_type_first",
            "train_type_first",
        ),
        ("train_upper_row_height", "not-a-number", 14.5, 14.5),
        ("train_upper_row_height", "0.5", 14.5, 14.5),
        ("train_upper_row_height", "100.5", 14.5, 14.5),
        ("train_upper_row_height", "1.25", 14.5, 14.5),
        ("train_upper_row_height", "NaN", 14.5, 14.5),
        ("train_lower_row_height", "Infinity", 23.0, 23.0),
        ("train_lower_row_height", "-Infinity", 23.0, 23.0),
        ("train_lower_row_height", "NaN", "Infinity", 20.0),
    ],
)
def test_settings_invalid_train_layout_submission_uses_saved_value(
    parsed_railway,
    monkeypatch,
    key: str,
    invalid_value: str,
    saved_value: str | float,
    expected: str | float,
) -> None:
    file_key = f"train-layout-invalid-file-{key}"
    saved_settings = {"display_settings": {"train": {key: saved_value}}}
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            key: invalid_value,
        },
    )

    assert response.status_code == 200
    assert saved_settings["display_settings"]["train"][key] == expected


def test_train_column_width_is_saved_and_rendered_in_settings_form(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "train-column-width-file"
    saved_settings = {"display_settings": {"train": {}}}
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "load_station_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> None:
        saved_settings.update(kwargs)

    monkeypatch.setattr(routes, "save_station_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "train_column_width": "10.5",
        },
    )

    assert response.status_code == 200
    assert saved_settings["display_settings"]["train"]["train_column_width"] == 10.5
    assert routes._display_config_from_settings(saved_settings).train_column_width == 10.5
    assert 'name="train_column_width"' in response.text
    assert 'min="1"' in response.text
    assert 'max="50"' in response.text
    assert 'step="0.5"' in response.text
    assert "変更は保存後、プレビューに反映されます。" in response.text


def test_train_column_width_is_rendered_in_all_preview_layouts(
    monkeypatch,
    parsed_railway,
) -> None:
    timetable = StationTimetable(
        station_name="Width",
        down=[TimetableHour(5, [_layout_entry()])],
        up=[TimetableHour(5, [_layout_entry(index=1)])],
        train_types=[TrainType(0, "Express", "Exp")],
    )
    default_html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        hour_column_mode="center",
    )
    assert "--train-column-preview-width: 72.0px" in default_html
    assert "repeat(1, 72.0px) 44px repeat(1, 72.0px)" in default_html

    narrow_html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={"train_column_width": 10.5},
    )
    assert "--train-column-preview-width: 108.0px" in narrow_html

    center_html = _render_layout_page(
        monkeypatch,
        parsed_railway,
        timetable,
        train_settings={"train_column_width": 10.5},
        hour_column_mode="center",
    )
    assert "repeat(1, 108.0px) 44px repeat(1, 108.0px)" in center_html


def test_settings_tabs_render_in_specified_order(
    monkeypatch,
    parsed_railway,
) -> None:
    html = _post_settings(monkeypatch, parsed_railway)

    assert re.findall(
        r'data-settings-tab="([^"]+)"',
        html,
    ) == list(_SETTINGS_TAB_IDS)
    panel_ids = re.findall(
        r'id="settings-panel-([^"]+)"',
        html,
    )
    assert len(panel_ids) == 6
    assert set(panel_ids) == set(_SETTINGS_TAB_IDS)

    tab_buttons = re.findall(
        r'<button\b[^>]*\brole="tab"(?=[\s>])',
        html,
        flags=re.DOTALL,
    )
    assert len(tab_buttons) == 6
    assert html.count('role="tabpanel"') == 6

    for tab_id in _SETTINGS_TAB_IDS:
        assert f'aria-controls="settings-panel-{tab_id}"' in html
        assert f'aria-labelledby="settings-tab-{tab_id}"' in html

    assert re.search(
        r'<button[^>]+id="settings-tab-stations"[^>]+'
        r'role="tab"[^>]+aria-selected="true"[^>]+'
        r'aria-controls="settings-panel-stations"[^>]+tabindex="0"',
        html,
    )
    assert html.count('aria-selected="true"') == 1
    assert html.count('aria-selected="false"') == 5
    assert html.count('tabindex="-1"') == 5
    assert len(re.findall(
        r'<div[^>]+role="tabpanel"[^>]+hidden',
        html,
    )) == 5

    form_segment = _settings_form_segment(html)
    assert form_segment.count('<form id="settings-form"') == 1
    assert '<button type="submit" form="settings-form">設定を保存</button>' in html
    assert re.search(
        r'<input[^>]+id="active_tab"[^>]+'
        r'name="active_tab"[^>]+value="stations"[^>]*>',
        form_segment,
    )

    for input_marker in (
        'name="alias_',
        'name="title_font_name"',
        'name="header_font_name"',
        'name="hour_column_mode"',
        'name="train_column_width"',
        'name="legend_row_height"',
        'name="train_type_color_',
    ):
        assert input_marker in form_segment

    panel_input_markers = {
        "stations": 'name="alias_',
        "title": 'name="title_font_name"',
        "header": 'name="header_font_name"',
        "hour": 'name="hour_column_mode"',
        "train": 'name="train_column_width"',
        "legend": 'name="legend_row_height"',
    }
    for tab_id, input_marker in panel_input_markers.items():
        assert input_marker in _settings_panel_segment(html, tab_id)

    train_panel = _settings_panel_segment(html, "train")
    assert 'name="train_type_color_' in train_panel

    title_panel = _settings_panel_segment(html, "title")
    title_font_input = re.search(
        r'<input[^>]+name="title_font_name"[^>]*>',
        title_panel,
    )
    assert title_font_input
    assert "disabled" not in title_font_input.group(0)

    hour_panel = _settings_panel_segment(html, "hour")
    assert "変更は保存後、プレビューに反映されます。" in hour_panel
    assert "画面幅が900px以下" in hour_panel

    train_panel = _settings_panel_segment(html, "train")
    assert "単位：Excel列幅。変更は保存後、プレビューに反映されます。" in train_panel
    assert (
        "行先・列車種別の表示、配置・表示順、上下段の高さの変更は"
        "保存後、プレビューに反映されます。"
    ) in train_panel


def test_settings_active_tab_is_selected_after_save(
    monkeypatch,
    parsed_railway,
) -> None:
    html = _post_settings(
        monkeypatch,
        parsed_railway,
        active_tab="train",
    )

    assert re.search(
        r'<input[^>]+id="active_tab"[^>]+'
        r'name="active_tab"[^>]+value="train"[^>]*>',
        html,
    )
    assert re.search(
        r'<button[^>]+id="settings-tab-train"[^>]+'
        r'role="tab"[^>]+aria-selected="true"[^>]+'
        r'aria-controls="settings-panel-train"[^>]+tabindex="0"',
        html,
    )
    assert html.count('aria-selected="true"') == 1

    selected_panel = re.search(
        r'<div[^>]+id="settings-panel-train"[^>]+'
        r'role="tabpanel"[^>]+'
        r'aria-labelledby="settings-tab-train"[^>]*>',
        html,
    )
    assert selected_panel
    assert "hidden" not in selected_panel.group(0)

    for tab_id in _SETTINGS_TAB_IDS:
        if tab_id == "train":
            continue
        assert re.search(
            rf'<div[^>]+id="settings-panel-{tab_id}"[^>]+'
            rf'role="tabpanel"[^>]+'
            rf'aria-labelledby="settings-tab-{tab_id}"[^>]+hidden',
            html,
        )


def test_settings_invalid_or_missing_active_tab_falls_back(
    monkeypatch,
    parsed_railway,
) -> None:
    for active_tab in (None, "unknown"):
        html = _post_settings(
            monkeypatch,
            parsed_railway,
            active_tab=active_tab,
        )

        assert re.search(
            r'<input[^>]+id="active_tab"[^>]+'
            r'name="active_tab"[^>]+value="stations"[^>]*>',
            html,
        )
        assert re.search(
            r'<button[^>]+id="settings-tab-stations"[^>]+'
            r'role="tab"[^>]+aria-selected="true"[^>]+'
            r'aria-controls="settings-panel-stations"[^>]+tabindex="0"',
            html,
        )
        assert html.count('aria-selected="true"') == 1

```

