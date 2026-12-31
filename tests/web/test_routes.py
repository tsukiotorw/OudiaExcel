import re
from copy import deepcopy
from dataclasses import fields
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import quote
from zipfile import ZipFile

from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.requests import Request
from openpyxl import load_workbook
import pytest

from src.application.preset_settings import (
    Preset,
    load_presets_json,
    presets_to_json,
)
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
        "_load_railway_settings",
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
        "_load_railway_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)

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
        "_load_railway_settings",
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


def test_display_config_settings_round_trip_preserves_all_attributes() -> None:
    config = TimetableDisplayConfig(
        train_type_colors={2: "A1B2C3"},
        train_type_fills={2: "D4E5F6"},
        train_type_visible={2: False},
        train_type_minute_highlight_enabled={2: True},
        train_type_minute_highlight_fills={2: "112233"},
        train_type_column_visible={2: False},
        title_fill="123456",
        title_font_color="654321",
        title_font_name="Title Font",
        title_font_size=16,
        up_header_text="Inbound",
        down_header_text="Outbound",
        header_fill="ABCDEF",
        up_header_fill="AABBCC",
        down_header_fill="DDEEFF",
        header_font_color="010203",
        header_font_name="Header Font",
        header_font_size=13,
        timetable_fill="102030",
        timetable_alt_fill="405060",
        timetable_border_color="708090",
        timetable_border_width="double",
        up_timetable_fill="112233",
        up_timetable_alt_fill="223344",
        down_timetable_fill="334455",
        down_timetable_alt_fill="445566",
        hour_column_mode="center",
        train_column_width=9.5,
        train_upper_row_height=15.5,
        train_lower_row_height=22.5,
        train_fill="ABC123",
        show_legend=False,
        show_train_type_legend=False,
        show_up_destination_legend=False,
        show_down_destination_legend=False,
    )
    config.title_border.top.enabled = True
    config.title_border.top.color = "123456"
    config.header_border.right.enabled = True
    config.header_border.right.style = "double"
    config.hour_border.bottom.enabled = True
    config.train_border.left.enabled = True
    config.train_separator.enabled = True
    config.legend_border.top.enabled = True

    current_settings = {
        "display_settings": {
            "web_only_flag": "keep",
            "train": {"web_train_option": 7},
            "timetable": {"web_timetable_option": "keep"},
        },
        "legend_settings": {"web_legend_option": True},
        "station_aliases": {"Station": "Alias"},
        "train_type_fills": {"9": "999999"},
    }
    original_settings = deepcopy(current_settings)

    converted = routes._display_settings_from_config(config, current_settings)
    restored = routes._display_config_from_settings(converted)

    assert restored == config
    assert current_settings == original_settings
    assert converted["display_settings"]["web_only_flag"] == "keep"
    assert converted["display_settings"]["train"]["web_train_option"] == 7
    assert (
        converted["display_settings"]["timetable"]["web_timetable_option"]
        == "keep"
    )
    assert converted["station_aliases"] == {"Station": "Alias"}
    assert converted["train_type_colors"] == {"2": "A1B2C3"}
    assert converted["train_type_fills"] == {"2": "D4E5F6"}
    assert converted["display_settings"]["train_type_fills"] == {
        "2": "D4E5F6"
    }
    assert converted["display_settings"]["train_type_minute_highlight_enabled"] == {
        2: True
    }
    assert converted["legend_settings"]["show_legend"] is False
    assert converted["legend_settings"]["show_train_type_legend"] is False


@pytest.mark.parametrize(
    ("config_fill", "expected_fill", "expected_enabled"),
    [
        (None, "ABCDEF", False),
        ("123456", "123456", True),
    ],
)
def test_display_settings_from_config_preserves_train_fill_color(
    config_fill: str | None,
    expected_fill: str,
    expected_enabled: bool,
) -> None:
    config = TimetableDisplayConfig(train_fill=config_fill)
    current_settings = {
        "display_settings": {
            "train": {
                "train_fill": "ABCDEF",
                "train_fill_enabled": True,
            }
        }
    }

    converted = routes._display_settings_from_config(config, current_settings)
    train_settings = converted["display_settings"]["train"]

    assert train_settings["train_fill"] == expected_fill
    assert train_settings["train_fill_enabled"] is expected_enabled


def test_display_config_round_trip_keeps_uneditable_timetable_fields_on_save(
    parsed_railway,
    monkeypatch,
) -> None:
    railway_id = _register_railway(parsed_railway, "hidden-timetable-fields")
    saved_settings = {
        "display_settings": {
            "timetable": {
                "fill": "112233",
                "alt_fill": "223344",
                "border_color": "334455",
                "border_width": "medium",
            }
        }
    }
    monkeypatch.setattr(
        routes,
        "_load_railway_settings",
        lambda _railway_id, _session_id: saved_settings,
    )
    monkeypatch.setattr(
        routes,
        "_save_railway_settings",
        lambda **kwargs: saved_settings.update(kwargs) or True,
    )

    response = _test_client().post(
        "/settings",
        data={"railway_id": railway_id, "fill": "#ABCDEF"},
    )

    assert response.status_code == 200
    assert saved_settings["display_settings"]["timetable"] == {
        "up_fill": "FAFAFA",
        "up_alt_fill": "C8E6C9",
        "down_fill": "FAFAFA",
        "down_alt_fill": "C8E6C9",
        "fill": "112233",
        "alt_fill": "223344",
        "border_color": "334455",
        "border_width": "medium",
    }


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
        "_load_railway_settings",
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
        "_load_railway_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda *_args: deepcopy(saved_settings),
    )
    monkeypatch.setattr(
        routes,
        "_save_railway_settings",
        lambda **_kwargs: True,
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
    current_time = [0.0]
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
    monkeypatch.setattr(routes, "_load_railway_settings", lambda *_args: {})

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
        "_load_railway_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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


def test_save_settings_preserves_unknown_train_display_setting(
    parsed_railway,
    monkeypatch,
) -> None:
    file_key = "unknown-train-setting-file"
    saved_settings = {
        "display_settings": {
            "train": {
                "train_column_width": 5.0,
                "web_future_option": "preserve-me",
            }
        }
    }
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "_load_railway_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
    response = _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
            "train_column_width": "9.5",
        },
    )

    assert response.status_code == 200
    assert (
        saved_settings["display_settings"]["train"]["web_future_option"]
        == "preserve-me"
    )
    assert (
        saved_settings["display_settings"]["train"]["train_column_width"]
        == 9.5
    )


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


@pytest.mark.parametrize(
    "striped_train_fill",
    ["none", "both", "metadata", "minute"],
)


def test_excel_export_receives_saved_center_hour_column_mode(
    parsed_railway,
    monkeypatch,
    striped_train_fill: str,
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
                "striped_train_fill": striped_train_fill,
            },
        }
    }
    exported_configs = []
    railway_id = _register_railway(parsed_railway, file_key)
    monkeypatch.setattr(
        routes,
        "_load_railway_settings",
        lambda *_args: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    def export_timetable(_timetable, output_path, display_config) -> None:
        exported_configs.append(display_config)
        output_path.write_bytes(b"xlsx-placeholder")

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
    assert exported_configs[0].striped_train_fill == striped_train_fill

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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda *_args: saved_settings,
    )
    monkeypatch.setattr(
        routes,
        "_save_railway_settings",
        lambda **kwargs: (saved_settings.update(kwargs) or True),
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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
        "_load_railway_settings",
        lambda _session_id, _file_key: saved_settings,
    )

    def save_settings(**kwargs) -> bool:
        saved_settings.update(kwargs)
        return True

    monkeypatch.setattr(routes, "_save_railway_settings", save_settings)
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


def test_reuploading_same_file_reuses_railway_settings(monkeypatch) -> None:
    session_id = "same-file-upload-session"
    uploaded_railway = Railway(
        "Upload",
        stations=[Station(0, "A")],
    )
    monkeypatch.setattr(
        routes,
        "load_oud2",
        lambda _path: uploaded_railway,
    )
    client = _test_client(session_id)

    def upload():
        return client.post(
            "/",
            files={
                "file": (
                    "same.oud2",
                    BytesIO(b"same railway bytes"),
                    "application/octet-stream",
                )
            },
        )

    first_response = upload()
    first_id_match = re.search(
        r'<input type="hidden" name="railway_id" value="([^"]+)"',
        first_response.text,
    )
    assert first_id_match is not None
    first_railway_id = first_id_match.group(1)
    save_response = client.post(
        "/settings",
        data={
            "railway_id": first_railway_id,
            "station_index": "0",
            "alias_0": "AA",
            "no_mark_0": "true",
            "show_legend": "true",
            "header_font_name": "Upload Header",
        },
    )
    assert save_response.status_code == 200

    second_response = upload()
    second_id_match = re.search(
        r'<input type="hidden" name="railway_id" value="([^"]+)"',
        second_response.text,
    )

    assert second_id_match is not None
    assert second_id_match.group(1) == first_railway_id
    assert re.search(
        r'name="alias_0"\s+value="AA"',
        second_response.text,
    )
    assert re.search(
        r'name="no_mark_0"[\s\S]{0,200}?checked',
        second_response.text,
    )
    assert routes.railway_store.get_settings(
        first_railway_id,
        session_id,
    )["legend_settings"]["show_legend"] is True
    assert routes._display_config_from_settings(
        routes.railway_store.get_settings(first_railway_id, session_id)
    ).header_font_name == "Upload Header"


def test_session_cookie_secure_environment_setting(monkeypatch) -> None:
    monkeypatch.delenv("OUDIAEXCEL_COOKIE_SECURE", raising=False)
    default_response = routes._set_session_cookie(
        routes.HTMLResponse(""),
        "cookie-session",
        True,
    )
    default_cookie = default_response.headers["set-cookie"].lower()
    assert "; secure" not in default_cookie
    assert "httponly" in default_cookie
    assert "samesite=lax" in default_cookie
    assert "max-age=2592000" in default_cookie

    for value, expected_secure in (
        ("true", True),
        ("TRUE", True),
        ("false", False),
        ("FaLsE", False),
    ):
        monkeypatch.setenv("OUDIAEXCEL_COOKIE_SECURE", value)
        response = routes._set_session_cookie(
            routes.HTMLResponse(""),
            "cookie-session",
            True,
        )
        cookie = response.headers["set-cookie"].lower()
        assert ("; secure" in cookie) is expected_secure
        assert "httponly" in cookie
        assert "samesite=lax" in cookie
        assert "max-age=2592000" in cookie


@pytest.mark.parametrize("value", ("", "yes", "1", "invalid"))
def test_invalid_session_cookie_secure_setting_fails_clearly(
    monkeypatch,
    value: str,
) -> None:
    monkeypatch.setenv("OUDIAEXCEL_COOKIE_SECURE", value)

    with pytest.raises(ValueError, match="OUDIAEXCEL_COOKIE_SECURE"):
        routes._set_session_cookie(
            routes.HTMLResponse(""),
            "cookie-session",
            True,
        )


def test_display_settings_from_config_rounds_to_web_input_steps() -> None:
    config = TimetableDisplayConfig(
        train_column_width=7.3,
        train_upper_row_height=18.2,
        train_lower_row_height=20.3,
        legend_row_height=24.25,
    )

    restored = routes._display_config_from_settings(
        routes._display_settings_from_config(config, {})
    )

    assert restored.train_column_width == 7.5
    assert restored.train_upper_row_height == 18.0
    assert restored.train_lower_row_height == 20.5
    assert restored.legend_row_height == 24.2


def test_preview_receives_common_up_fill(parsed_railway, monkeypatch) -> None:
    railway_id = _register_railway(parsed_railway, "common-up-fill")
    settings = routes._display_settings_from_config(
        TimetableDisplayConfig(
            timetable_fill="112233",
            timetable_alt_fill="445566",
        ),
        {},
    )
    monkeypatch.setattr(
        routes,
        "_load_railway_settings",
        lambda *_args: settings,
    )

    response = _test_client().post(
        "/station",
        data={
            "railway_id": railway_id,
            "station_index": str(parsed_railway.stations[0].index),
        },
    )

    assert 'data-common-fill="#112233"' in response.text
    assert 'data-common-fill="#445566"' in response.text
    assert 'value="#FAFAFA" data-default-fill="#FAFAFA"' in response.text


def _preset_form(railway_id: str) -> dict[str, str]:
    return {
        "railway_id": railway_id,
        "preset_name": "テスト/デザイン",
        "title_font_name": "Unsaved Font",
        "title_fill": "#112233",
        "striped_train_fill": "minute",
        "train_column_width": "9.5",
        "alias_0": "略称",
        "train_type_color_0": "#ABCDEF",
    }


def test_download_preset_uses_form_values_without_saving(
    parsed_railway,
) -> None:
    railway_id = _register_railway(parsed_railway, "preset-download")
    client = _test_client()
    client.post(
        "/settings",
        data={"railway_id": railway_id, "title_font_name": "Saved Font"},
    )
    before = routes._load_railway_settings(railway_id, "test-session")

    response = client.post("/presets/download", data=_preset_form(railway_id))

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert quote("テスト_デザイン.json") in response.headers[
        "content-disposition"
    ]
    assert routes._load_railway_settings(railway_id, "test-session") == before

    (preset,) = load_presets_json(response.content)
    assert preset.name == "テスト/デザイン"
    assert preset.base_preset_id is None
    assert preset.config.title_font_name == "Unsaved Font"
    # 有効チェックがないので、色を送っても未指定になる
    assert preset.config.title_fill is None
    assert preset.config.striped_train_fill == "minute"
    assert preset.config.train_column_width == 9.5
    assert "略称" not in response.text
    assert "train_type_colors" not in response.text
    assert "ABCDEF" not in response.text


def test_download_preset_matches_saved_settings(parsed_railway) -> None:
    railway_id = _register_railway(parsed_railway, "preset-parity")
    client = _test_client()
    form = _preset_form(railway_id)
    downloaded = client.post("/presets/download", data=form)
    client.post("/settings", data=form)
    saved = routes._display_config_from_settings(
        routes._load_railway_settings(railway_id, "test-session")
    )

    (preset,) = load_presets_json(downloaded.content)

    excluded = {
        "train_type_colors",
        "train_type_fills",
        "train_type_visible",
        "train_type_column_visible",
        "train_type_minute_highlight_enabled",
        "train_type_minute_highlight_fills",
    }
    for field in fields(TimetableDisplayConfig):
        if field.name not in excluded:
            assert getattr(preset.config, field.name) == getattr(
                saved, field.name
            ), field.name


@pytest.mark.parametrize(
    ("session_id", "name"),
    [("test-session", "  "), ("another-session", "name")],
)
def test_download_preset_rejects_invalid_request(
    parsed_railway,
    session_id: str,
    name: str,
) -> None:
    railway_id = _register_railway(parsed_railway, "preset-rejected")

    response = _test_client(session_id).post(
        "/presets/download",
        data={"railway_id": railway_id, "preset_name": name},
    )

    assert "content-disposition" not in response.headers
    assert response.headers["content-type"].startswith("text/html")


def _upload_preset(client, railway_id: str, content, **form):
    return client.post(
        "/presets/upload",
        data={"railway_id": railway_id, **form},
        files={"preset_file": ("design.json", content, "application/json")},
    )


def _presets_json(*presets: tuple[str, str]) -> str:
    return presets_to_json(
        [
            Preset(
                id=preset_id,
                name=preset_id,
                base_preset_id=None,
                config=TimetableDisplayConfig(title_font_name=font_name),
            )
            for preset_id, font_name in presets
        ]
    )


def test_upload_preset_applies_design_and_keeps_railway_settings(
    parsed_railway,
) -> None:
    client = _test_client()
    form = {
        "alias_0": "略称",
        "no_mark_1": "true",
        "train_type_color_0": "#ABCDEF",
        "train_type_fill_enabled_0": "true",
        "train_type_fill_0": "#123456",
        "train_type_minute_highlight_enabled_0": "true",
        "train_type_minute_highlight_fill_0": "#654321",
        "title_font_name": "Unsaved Font",
    }
    saved_id = _register_railway(parsed_railway, "preset-upload-saved")
    client.post("/settings", data={"railway_id": saved_id, **form})
    expected = routes._load_railway_settings(saved_id, "test-session")
    railway_id = _register_railway(parsed_railway, "preset-upload")

    response = _upload_preset(
        client, railway_id, _presets_json(("a", "Preset Font")), **form
    )

    assert response.status_code == 200
    assert "プリセット「a」を適用しました。" in response.text
    actual = routes._load_railway_settings(railway_id, "test-session")
    actual_config = routes._display_config_from_settings(actual)
    expected_config = routes._display_config_from_settings(expected)
    assert actual_config.title_font_name == "Preset Font"
    for key in ("station_aliases", "station_no_mark"):
        assert actual[key] == expected[key]
    for name in (
        "train_type_colors",
        "train_type_fills",
        "train_type_visible",
        "train_type_column_visible",
        "train_type_minute_highlight_enabled",
        "train_type_minute_highlight_fills",
    ):
        assert getattr(actual_config, name) == getattr(expected_config, name)


def test_upload_preset_applies_selected_preset(parsed_railway) -> None:
    railway_id = _register_railway(parsed_railway, "preset-select")

    _upload_preset(
        _test_client(),
        railway_id,
        _presets_json(("a", "Font A"), ("b", "Font B")),
        preset_id="b",
    )

    settings = routes._load_railway_settings(railway_id, "test-session")
    config = routes._display_config_from_settings(settings)
    assert config.title_font_name == "Font B"


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "",
        " " * (1024 * 1024 + 1),
        _presets_json(("a", "Font A"), ("b", "Font B")),
    ],
    ids=["broken", "empty", "too-large", "not-selected"],
)
def test_upload_preset_rejects_file_without_saving(
    parsed_railway,
    content: str,
) -> None:
    railway_id = _register_railway(parsed_railway, "preset-reject")
    client = _test_client()
    client.post(
        "/settings",
        data={"railway_id": railway_id, "title_font_name": "Saved Font"},
    )
    before = routes._load_railway_settings(railway_id, "test-session")

    response = _upload_preset(
        client, railway_id, content, title_font_name="Unsaved Font"
    )

    assert response.status_code == 200
    assert "を適用しました" not in response.text
    assert routes._load_railway_settings(railway_id, "test-session") == before


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (_presets_json(("a", "Font A")), 'data-design-applied="true"'),
        ("broken", 'data-design-applied=""'),
    ],
)
def test_upload_preset_marks_page_for_design_record(
    parsed_railway,
    content: str,
    expected: str,
) -> None:
    railway_id = _register_railway(parsed_railway, "preset-record")

    response = _upload_preset(_test_client(), railway_id, content)

    assert expected in response.text


def test_uploaded_font_names_cannot_inject_css(parsed_railway) -> None:
    railway_id = _register_railway(parsed_railway, "css-upload")
    injected = "x'; background-image: url(/leak); a:'"
    content = _presets_json(("a", injected))

    response = _upload_preset(_test_client(), railway_id, content)

    assert "background-image: url(/leak);" not in response.text
    config = routes._display_config_from_settings(
        routes._load_railway_settings(railway_id, "test-session")
    )
    assert config.title_font_name == "x background-image: url(/leak) a:"


def test_save_settings_removes_unsafe_characters(parsed_railway) -> None:
    railway_id = _register_railway(parsed_railway, "unsafe-form")

    _test_client().post(
        "/settings",
        data={
            "railway_id": railway_id,
            "up_header_text": "上\u0001り",
            "title_font_name": "Font';}",
        },
    )

    config = routes._display_config_from_settings(
        routes._load_railway_settings(railway_id, "test-session")
    )
    assert config.up_header_text == "上り"
    assert config.title_font_name == "Font"

