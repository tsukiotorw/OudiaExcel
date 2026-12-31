
import hashlib
import os
import re
import secrets
from copy import deepcopy
from dataclasses import asdict, fields, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile as FormUploadFile

from src.application.excel_export import export_station_timetable
from src.application.oud2_loader import load_oud2
from src.application.preset_validation import has_unsafe_character
from src.application.preset_settings import (
    MAX_PRESET_JSON_BYTES,
    Preset,
    apply_preset,
    load_presets_json,
    presets_to_json,
)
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

WEB_DIR = Path(__file__).resolve().parent
_COOKIE_SECURE_ENV = "OUDIAEXCEL_COOKIE_SECURE"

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
    secure = _read_cookie_secure()
    if is_new_session:
        response.set_cookie(
            key="session_id",
            value=session_id,
            httponly=True,
            samesite="lax",
            secure=secure,
            max_age=60 * 60 * 24 * 30,
        )

    return response


def _read_cookie_secure() -> bool:
    value = os.environ.get(_COOKIE_SECURE_ENV)
    if value is None:
        return False

    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False

    raise ValueError(
        f"{_COOKIE_SECURE_ENV} must be 'true' or 'false', got {value!r}"
    )


def _load_railway_settings(
    railway_id: str,
    session_id: str,
) -> dict | None:
    return railway_store.get_settings(railway_id, session_id)


def _save_railway_settings(
    railway_id: str,
    session_id: str,
    station_aliases: dict[str, str],
    station_no_mark: dict[str, bool],
    train_type_colors: dict[int, str] | None = None,
    train_type_fills: dict[int, str] | None = None,
    legend_settings: dict[str, bool] | None = None,
    display_settings: dict | None = None,
) -> bool:
    return railway_store.save_settings(
        railway_id=railway_id,
        session_id=session_id,
        station_aliases=station_aliases,
        station_no_mark=station_no_mark,
        train_type_colors=train_type_colors,
        train_type_fills=train_type_fills,
        legend_settings=legend_settings,
        display_settings=display_settings,
    )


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
    config.timetable_fill = _validated_color(
        timetable_settings.get("fill"),
        config.timetable_fill,
    )
    config.timetable_alt_fill = _validated_color(
        timetable_settings.get("alt_fill"),
        config.timetable_alt_fill,
    )
    config.timetable_border_color = _validated_color(
        timetable_settings.get("border_color"),
        config.timetable_border_color,
    )
    timetable_border_width = timetable_settings.get("border_width")
    config.timetable_border_width = (
        timetable_border_width
        if isinstance(timetable_border_width, str)
        else config.timetable_border_width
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

    config.striped_train_fill = (
        _valid_choice(
            train_settings.get("striped_train_fill"),
            ("none", "both", "metadata", "minute"),
        )
        or config.striped_train_fill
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


def _display_settings_from_config(
    config: TimetableDisplayConfig,
    current_settings: dict,
) -> dict:
    """Convert a display config back to the Web settings structure."""
    result = deepcopy(current_settings)
    display_settings = result.get("display_settings", {})
    if not isinstance(display_settings, dict):
        display_settings = {}
    else:
        display_settings = deepcopy(display_settings)

    def update_section(key: str, values: dict) -> None:
        saved = display_settings.get(key, {})
        section = deepcopy(saved) if isinstance(saved, dict) else {}
        section.update(values)
        display_settings[key] = section

    saved_train_settings = display_settings.get("train", {})
    saved_train_fill = (
        saved_train_settings.get("train_fill")
        if isinstance(saved_train_settings, dict)
        else None
    )

    # プリセット由来のフォント名も、CSSに安全な形にする。
    defaults = TimetableDisplayConfig()
    cleaned_names = {}
    for field in fields(TimetableDisplayConfig):
        value = getattr(config, field.name)
        if field.name.endswith("font_name") and value is not None:
            cleaned_names[field.name] = _clean_font_name(value) or getattr(
                defaults, field.name
            )
    config = replace(config, **cleaned_names)

    # Web入力欄の刻みに合わせる（合わない値は保存時に失われるため）。
    def to_half(value: float) -> float:
        return round(value * 2) / 2

    update_section(
        "title",
        {
            "font_name": config.title_font_name,
            "font_size": config.title_font_size,
            "font_color": config.title_font_color,
            "fill": config.title_fill,
            "borders": asdict(config.title_border),
        },
    )
    update_section(
        "header",
        {
            "font_name": config.header_font_name,
            "font_size": config.header_font_size,
            "font_color": config.header_font_color,
            "fill": config.header_fill,
            "up_header_text": config.up_header_text,
            "down_header_text": config.down_header_text,
            "up_fill": config.up_header_fill,
            "down_fill": config.down_header_fill,
        },
    )
    update_section(
        "hour",
        {
            "font_name": config.hour_font_name,
            "font_size": config.hour_font_size,
            "font_color": config.hour_font_color,
            "fill": config.hour_fill,
        },
    )
    display_settings["hour_column_mode"] = config.hour_column_mode
    update_section(
        "timetable",
        {
            "up_fill": config.up_timetable_fill,
            "up_alt_fill": config.up_timetable_alt_fill,
            "down_fill": config.down_timetable_fill,
            "down_alt_fill": config.down_timetable_alt_fill,
            "fill": config.timetable_fill,
            "alt_fill": config.timetable_alt_fill,
            "border_color": config.timetable_border_color,
            "border_width": config.timetable_border_width,
        },
    )
    update_section(
        "train",
        {
            "train_column_width": to_half(config.train_column_width),
            "destination_position": config.destination_position,
            "train_type_position": config.train_type_position,
            "metadata_order": config.metadata_order,
            "train_upper_row_height": to_half(config.train_upper_row_height),
            "train_lower_row_height": to_half(config.train_lower_row_height),
            "metadata_font_name": config.metadata_font_name,
            "metadata_font_size": config.metadata_font_size,
            "minute_font_name": config.minute_font_name,
            "minute_font_size": config.minute_font_size,
            "destination_font_name": config.destination_font_name,
            "destination_font_size": config.destination_font_size,
            "destination_font_color": config.destination_font_color,
            "destination_font_mode": config.destination_font_mode,
            "train_type_font_name": config.train_type_font_name,
            "train_type_font_size": config.train_type_font_size,
            "train_type_font_color": config.train_type_font_color,
            "train_type_font_mode": config.train_type_font_mode,
            "minute_font_mode": config.minute_font_mode,
            "train_font_color": config.train_font_color,
            "train_fill": (
                config.train_fill
                if config.train_fill is not None
                else saved_train_fill
            ),
            "train_fill_enabled": config.train_fill is not None,
            "show_destination": config.show_destination,
            "use_train_type_short_name": config.use_train_type_short_name,
            "minute_color_mode": config.minute_color_mode,
            "striped_train_fill": config.striped_train_fill,
            "minute_font_color": config.minute_font_color,
        },
    )
    display_settings["train_border"] = asdict(config.train_border)
    display_settings["train_minute_border"] = asdict(config.train_separator)
    update_section(
        "legend",
        {
            "label_font_name": config.legend_label_font_name,
            "label_font_size": config.legend_label_font_size,
            "label_font_color": config.legend_label_font_color,
            "label_fill": config.legend_label_fill,
            "font_name": config.legend_font_name,
            "font_size": config.legend_font_size,
            "fill": config.legend_fill,
            "font_color": config.legend_font_color,
            "row_height": round(config.legend_row_height, 1),
            "show_destination_legend": config.show_destination_legend,
            "show_up_destination_legend": config.show_up_destination_legend,
            "show_down_destination_legend": config.show_down_destination_legend,
        },
    )
    display_settings["show_legend"] = config.show_legend
    display_settings["show_train_type_legend"] = config.show_train_type_legend
    display_settings["header_border"] = asdict(config.header_border)
    display_settings["hour_border"] = asdict(config.hour_border)
    display_settings["legend_border"] = asdict(config.legend_border)

    def string_keys(values: dict) -> dict[str, object]:
        return {str(index): value for index, value in values.items()}

    display_settings["train_type_column_visible"] = string_keys(
        config.train_type_column_visible
    )
    display_settings["train_type_legend_visible"] = string_keys(
        config.train_type_visible
    )
    display_settings["train_type_fills"] = string_keys(config.train_type_fills)
    display_settings["train_type_minute_highlight_enabled"] = deepcopy(
        config.train_type_minute_highlight_enabled
    )
    display_settings["train_type_minute_highlight_fills"] = string_keys(
        config.train_type_minute_highlight_fills
    )

    result["train_type_colors"] = string_keys(config.train_type_colors)
    result["train_type_fills"] = string_keys(config.train_type_fills)
    legend_settings = result.get("legend_settings", {})
    if not isinstance(legend_settings, dict):
        legend_settings = {}
    else:
        legend_settings = deepcopy(legend_settings)
    legend_settings["show_legend"] = config.show_legend
    legend_settings["show_train_type_legend"] = config.show_train_type_legend
    result["legend_settings"] = legend_settings
    result["display_settings"] = display_settings
    return result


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
    design_applied: bool = False,
):
    active_tab = _normalize_active_tab(active_tab)
    railway = None
    if railway_id is not None:
        stored_railway = railway_store.get(railway_id, session_id)
        if stored_railway is None:
            error = _EXPIRED_RAILWAY_ERROR
        else:
            railway, _ = stored_railway

    timetable = None
    settings = {}

    if railway is not None and railway_id is not None:
        stored_settings = _load_railway_settings(railway_id, session_id)
        if stored_settings is not None:
            settings = stored_settings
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
            "timetable_common_fill": display_config.timetable_fill,
            "timetable_common_alt_fill": display_config.timetable_alt_fill,
            "show_legend": show_legend,
            "show_train_type_legend": show_train_type_legend,
            "display_settings": display_settings,
            "active_tab": active_tab,
            "design_applied": design_applied,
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


# フォント名はCSSに埋め込むため、値を区切れる文字は取り除く。
_CSS_UNSAFE_CHARACTERS = frozenset("'\"\\;{}<>")


def _clean_text(value: str) -> str:
    """Excel出力などで使えない文字を取り除く。"""
    return "".join(
        char for char in value if not has_unsafe_character(char)
    )


def _clean_font_name(value: str) -> str:
    return "".join(
        char for char in _clean_text(value)
        if char not in _CSS_UNSAFE_CHARACTERS
    ).strip()


def _build_settings_from_form(
    form_data,
    railway: Railway,
    existing_settings: dict,
) -> dict:
    """フォーム値と既存設定から、保存する設定を組み立てる（保存はしない）。"""
    form_data = {
        key: (
            _clean_font_name(value) if key.endswith("font_name")
            else _clean_text(value)
        ) if isinstance(value, str) else value
        for key, value in form_data.items()
    }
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

    # 引数の既存設定は変更しない
    display_settings = deepcopy(
        existing_settings.get("display_settings", {})
    )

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

    train_display_settings = deepcopy(saved_train_display)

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
    timetable_settings = {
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
    timetable_settings.update(
        {
            "fill": existing_config.timetable_fill,
            "alt_fill": existing_config.timetable_alt_fill,
            "border_color": existing_config.timetable_border_color,
            "border_width": existing_config.timetable_border_width,
        }
    )
    display_settings["timetable"] = timetable_settings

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

    return {
        "station_aliases": station_aliases,
        "station_no_mark": station_no_mark,
        "train_type_colors": train_type_colors,
        "train_type_fills": train_type_fills,
        "legend_settings": legend_settings,
        "display_settings": display_settings,
    }


def _preset_filename(name: str) -> str:
    """プリセット名を、ダウンロード用のファイル名にする。"""
    safe_name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name).strip(" .")
    return f"{safe_name or 'preset'}.json"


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

    railway, _ = stored_railway
    form_data = await request.form()
    active_tab = _normalize_active_tab(form_data.get("active_tab"))

    settings = _build_settings_from_form(
        form_data,
        railway,
        _load_railway_settings(railway_id, session_id) or {},
    )

    saved = _save_railway_settings(
        railway_id=railway_id,
        session_id=session_id,
        **settings,
    )
    if not saved:
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
        )
        return _set_session_cookie(response, session_id, is_new_session)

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


@router.post("/presets/download")
async def download_preset(
    request: Request,
    railway_id: str = Form(...),
    preset_name: str = Form(""),
):
    """画面の入力値を、保存せずにプリセットJSONとして返す。"""
    session_id, is_new_session = _get_session_id(request)

    def error_page(error: str | None = None):
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
            error=error,
        )
        return _set_session_cookie(response, session_id, is_new_session)

    stored_railway = railway_store.get(railway_id, session_id)
    if stored_railway is None:
        return error_page()

    name = preset_name.strip()
    if not name:
        return error_page("プリセット名を入力してください。")

    railway, _ = stored_railway
    settings = _build_settings_from_form(
        await request.form(),
        railway,
        _load_railway_settings(railway_id, session_id) or {},
    )
    preset = Preset(
        id=secrets.token_hex(8),
        name=name,
        base_preset_id=None,
        config=_display_config_from_settings(settings),
    )

    try:
        content = presets_to_json([preset])
    except ValueError:
        return error_page("プリセットに使用できない文字や値が含まれています。")

    response = Response(
        content=content,
        media_type="application/json",
        headers={
            "Content-Disposition": (
                'attachment; filename="preset.json"; '
                f"filename*=UTF-8''{quote(_preset_filename(name), safe='')}"
            )
        },
    )
    return _set_session_cookie(response, session_id, is_new_session)


@router.post("/presets/upload", response_class=HTMLResponse)
async def upload_preset(
    request: Request,
    railway_id: str = Form(...),
    station_index: str = Form(""),
    active_tab: str = Form("title"),
    preset_id: str = Form(""),
):
    """プリセットJSONを検証して適用し、保存する。"""
    session_id, is_new_session = _get_session_id(request)

    def page(
        *,
        error: str | None = None,
        message: str | None = None,
        design_applied: bool = False,
    ):
        try:
            selected_index = int(station_index)
        except ValueError:
            selected_index = None
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
            station_index=selected_index,
            error=error,
            message=message,
            active_tab=active_tab,
            design_applied=design_applied,
        )
        return _set_session_cookie(response, session_id, is_new_session)

    stored_railway = railway_store.get(railway_id, session_id)
    if stored_railway is None:
        return page()

    form_data = await request.form()
    preset_file = form_data.get("preset_file")
    if not isinstance(preset_file, FormUploadFile) or not preset_file.filename:
        return page(error="プリセットファイルを選択してください。")

    # 上限を1バイト超えて読めれば、大きすぎると判定できる。
    data = await preset_file.read(MAX_PRESET_JSON_BYTES + 1)
    try:
        presets = load_presets_json(data)
    except ValueError as error:
        return page(error=f"プリセットを読み込めませんでした。{error}")

    if not preset_id and len(presets) == 1:
        preset_id = presets[0].id
    preset = next((item for item in presets if item.id == preset_id), None)
    if preset is None:
        return page(error="適用するプリセットを選択してください。")

    # 画面の現在値を基準にし、駅設定と列車種別の設定を維持する。
    railway, _ = stored_railway
    current_settings = _build_settings_from_form(
        form_data,
        railway,
        _load_railway_settings(railway_id, session_id) or {},
    )
    applied_config = apply_preset(
        _display_config_from_settings(current_settings),
        preset,
    )
    if not _save_railway_settings(
        railway_id=railway_id,
        session_id=session_id,
        **_display_settings_from_config(applied_config, current_settings),
    ):
        return page()

    return page(
        message=f"プリセット「{preset.name}」を適用しました。",
        design_applied=True,
    )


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

    railway, _ = stored_railway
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
    stored_railway = railway_store.get(railway_id, session_id)
    if stored_railway is None:
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
        )
        return _set_session_cookie(response, session_id, is_new_session)

    railway, _ = stored_railway
    settings = _load_railway_settings(railway_id, session_id)
    if settings is None:
        response = _render_page(
            request,
            session_id=session_id,
            railway_id=railway_id,
        )
        return _set_session_cookie(response, session_id, is_new_session)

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

