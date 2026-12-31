import json
import os
import stat
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import pytest

from src.application.preset_settings import (
    Preset,
    load_presets_json,
    load_official_presets,
    load_presets,
    presets_to_json,
    save_presets,
)


def test_json_string_round_trip_and_preserves_extra_config() -> None:
    preset = Preset(
        "preset-one", "表示", None, TimetableDisplayConfig(),
        {"future_option": {"enabled": True}},
    )
    restored = load_presets_json(presets_to_json([preset]).encode("utf-8"))
    assert restored[0].extra_config == {"future_option": {"enabled": True}}


def test_json_api_rejects_excessive_nesting() -> None:
    nested = "[]"
    for _ in range(25):
        nested = f"[{nested}]"
    with pytest.raises(ValueError):
        load_presets_json(
            '{"version":2,"presets":[],"unknown":' + nested + "}"
        )


def test_json_api_rejects_payload_over_one_mib() -> None:
    with pytest.raises(ValueError):
        load_presets_json(b" " * (1024 * 1024 + 1))


def test_json_api_rejects_invalid_unicode_surrogate() -> None:
    data = '{"version":2,"presets":[],"unknown":"\ud800"}'

    with pytest.raises(ValueError):
        load_presets_json(data)


def test_json_api_rejects_excessive_extra_config_nesting_on_export() -> None:
    nested: object = "value"
    for _ in range(preset_settings._MAX_PRESET_JSON_DEPTH + 1):
        nested = [nested]

    preset = Preset(
        "deep-nesting",
        "過剰ネスト",
        None,
        TimetableDisplayConfig(),
        {"future_option": nested},
    )

    with pytest.raises(ValueError):
        presets_to_json([preset])


from src.application import preset_settings
from src.timetable.display_config import (
    BorderConfig,
    BorderSideConfig,
    TimetableDisplayConfig,
)


@pytest.fixture
def oud2_path(tmp_path: Path) -> Path:
    path = tmp_path / "路線データ.oud2"
    path.touch()
    return path


def _write_single_preset(oud2_path: Path, config: dict) -> Path:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "presets": [
                    {
                        "id": "test-preset",
                        "name": "テスト",
                        "base_preset_id": None,
                        "config": config,
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def _assert_invalid_extra_config_preserves_file(
    oud2_path: Path,
    value: object,
) -> None:
    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )
    original_text = json.dumps({"version": 2, "presets": []})
    presets_path.write_text(original_text, encoding="utf-8")

    preset = Preset(
        "invalid-extra",
        "不正な未知設定",
        None,
        TimetableDisplayConfig(),
        extra_config={"future_value": value},
    )
    with pytest.raises(ValueError):
        save_presets(oud2_path, [preset])

    assert presets_path.read_text(encoding="utf-8") == original_text
    assert list(
        presets_path.parent.glob(f".{presets_path.name}.*.tmp")
    ) == []


def _official_preset(preset_id: str, name: str) -> dict:
    return {
        "id": preset_id,
        "name": name,
        "base_preset_id": None,
        "config": {},
    }


def _write_official_file(
    directory: Path,
    filename: str,
    document: dict,
) -> Path:
    path = directory / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, ensure_ascii=False),
        encoding="utf-8",
    )
    return path


def test_save_and_load_preset(oud2_path: Path) -> None:
    config = TimetableDisplayConfig(
        show_destination=False,
        up_header_text="北行",
        down_header_text="南行",
        train_type_colors={0: "008000", 2: "0000FF"},
        train_type_fills={0: "FFFF00"},
        train_type_visible={0: True, 2: False},
        train_type_column_visible={2: True},
        minute_color_mode="legend",
    )
    config.title_border = BorderConfig(
        top=BorderSideConfig(True, "FF0000", "medium"),
        bottom=BorderSideConfig(False, "000000", "thin"),
        left=BorderSideConfig(True, "00FF00", "dashed"),
        right=BorderSideConfig(True, "0000FF", "double"),
    )
    config.train_separator = BorderSideConfig(True, "AABBCC", "dotted")
    preset = Preset("user-1", "見やすい表示", "official-1", config)
    original_config_data = asdict(config)

    save_presets(oud2_path, [preset])
    loaded = load_presets(oud2_path)

    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )
    saved_data = json.loads(presets_path.read_text(encoding="utf-8"))
    assert saved_data["version"] == 2
    saved_config_data = saved_data["presets"][0]["config"]
    assert not (
        preset_settings._TRAIN_TYPE_CONFIG_FIELDS
        & saved_config_data.keys()
    )

    expected_config_data = original_config_data.copy()
    loaded_config_data = asdict(loaded[0].config)
    default_config = TimetableDisplayConfig()
    for name in preset_settings._TRAIN_TYPE_CONFIG_FIELDS:
        expected_config_data.pop(name)
        assert getattr(loaded[0].config, name) == getattr(
            default_config,
            name,
        )
        loaded_config_data.pop(name)

    assert loaded_config_data == expected_config_data
    assert asdict(config) == original_config_data
    assert isinstance(loaded[0].config.title_border, BorderConfig)
    assert isinstance(
        loaded[0].config.title_border.top,
        BorderSideConfig,
    )
    assert loaded[0].config.train_separator == config.train_separator
    assert loaded[0].config.minute_color_mode == "legend"

    _write_single_preset(oud2_path, original_config_data)
    loaded_with_excluded_fields = load_presets(oud2_path)[0].config
    for name in preset_settings._TRAIN_TYPE_CONFIG_FIELDS:
        assert getattr(loaded_with_excluded_fields, name) == getattr(
            default_config,
            name,
        )


def test_apply_official_preset_preserves_train_type_settings() -> None:
    current_config = TimetableDisplayConfig(
        show_destination=False,
        train_type_colors={0: "FF0000", 1: "00FF00"},
        train_type_fills={0: "FFFF00"},
        train_type_visible={0: False, 1: True},
        train_type_column_visible={0: True, 1: False},
        train_type_minute_highlight_enabled={0: True, 1: False},
        train_type_minute_highlight_fills={0: "FFF2CC", 1: "E2F0D9"},
    )

    preset_config = TimetableDisplayConfig(
        show_destination=True,
        title_font_size=20,
        train_type_colors={0: "000000"},
        train_type_fills={},
        train_type_visible={},
        train_type_column_visible={},
        train_type_minute_highlight_enabled={},
        train_type_minute_highlight_fills={},
    )

    preset = Preset(
        "official-test",
        "公式テスト",
        None,
        preset_config,
    )

    result = preset_settings.apply_official_preset(
        current_config,
        preset,
    )

    # 共通設定は公式プリセットの値になる。
    assert result.show_destination is True
    assert result.title_font_size == 20

    # 列車種別インデックスに依存する6項目は現在の設定を維持する。
    assert result.train_type_colors == {0: "FF0000", 1: "00FF00"}
    assert result.train_type_fills == {0: "FFFF00"}
    assert result.train_type_visible == {0: False, 1: True}
    assert result.train_type_column_visible == {0: True, 1: False}
    assert result.train_type_minute_highlight_enabled == {
        0: True,
        1: False,
    }
    assert result.train_type_minute_highlight_fills == {
        0: "FFF2CC",
        1: "E2F0D9",
    }

    # 元の設定オブジェクトは変更されない。
    assert current_config.show_destination is False
    assert current_config.train_type_colors == {
        0: "FF0000",
        1: "00FF00",
    }


def test_apply_official_preset_preserves_all_train_type_indexed_fields() -> None:
    current_config = TimetableDisplayConfig(
        train_type_colors={2: "AA0000"},
        train_type_fills={2: "AABBCC"},
        train_type_visible={2: False},
        train_type_column_visible={2: True},
        train_type_minute_highlight_enabled={2: True},
        train_type_minute_highlight_fills={2: "DDEEFF"},
    )
    preset_config = TimetableDisplayConfig(
        title_font_name="Preset Font",
        title_border=BorderConfig(
            top=BorderSideConfig(True, "123456", "medium"),
        ),
        hour_column_mode="center",
        train_type_colors={2: "000000"},
        train_type_fills={2: "FFFFFF"},
        train_type_visible={2: True},
        train_type_column_visible={2: False},
        train_type_minute_highlight_enabled={2: False},
        train_type_minute_highlight_fills={2: "000000"},
    )
    preset = Preset("official-six-fields", "公式6項目", None, preset_config)

    result = preset_settings.apply_official_preset(current_config, preset)

    assert result.train_type_colors == {2: "AA0000"}
    assert result.train_type_fills == {2: "AABBCC"}
    assert result.train_type_visible == {2: False}
    assert result.train_type_column_visible == {2: True}
    assert result.train_type_minute_highlight_enabled == {2: True}
    assert result.train_type_minute_highlight_fills == {2: "DDEEFF"}
    assert result.title_font_name == "Preset Font"
    assert result.title_border == preset_config.title_border
    assert result.hour_column_mode == "center"
    

def test_apply_preset_preserves_fields_and_isolates_mutable_values() -> None:
    current_config = TimetableDisplayConfig(
        show_destination=False,
        train_type_colors={2: "AA0000"},
        train_type_fills={2: "AABBCC"},
        train_type_visible={2: False},
        train_type_column_visible={2: True},
        train_type_minute_highlight_enabled={2: True},
        train_type_minute_highlight_fills={2: "DDEEFF"},
        title_border=BorderConfig(
            top=BorderSideConfig(True, "112233", "medium"),
        ),
    )
    preset_config = TimetableDisplayConfig(
        show_destination=True,
        title_font_size=20,
        train_type_colors={2: "000000"},
        train_type_fills={2: "FFFFFF"},
        train_type_visible={2: True},
        train_type_column_visible={2: False},
        train_type_minute_highlight_enabled={2: False},
        train_type_minute_highlight_fills={2: "000000"},
        title_border=BorderConfig(
            bottom=BorderSideConfig(True, "445566", "double"),
        ),
    )
    preset = Preset(
        "isolated-preset",
        "独立性テスト",
        None,
        preset_config,
        extra_config={"future_setting": "ignored"},
    )
    current_before = asdict(current_config)
    preset_before = asdict(preset_config)
    preset_extra_before = preset.extra_config.copy()

    result = preset_settings.apply_preset(current_config, preset)

    assert result.show_destination is True
    assert result.title_font_size == 20
    for name in preset_settings._TRAIN_TYPE_CONFIG_FIELDS:
        assert getattr(result, name) == getattr(current_config, name)
        assert getattr(result, name) is not getattr(current_config, name)
        assert getattr(result, name) is not getattr(preset_config, name)
    assert result.title_border == preset_config.title_border
    assert result.title_border is not current_config.title_border
    assert result.title_border is not preset_config.title_border
    assert result.title_border.bottom is not current_config.title_border.bottom
    assert result.title_border.bottom is not preset_config.title_border.bottom
    assert not hasattr(result, "future_setting")

    result.train_type_colors[2] = "123456"
    result.title_border.bottom.enabled = False

    assert asdict(current_config) == current_before
    assert asdict(preset_config) == preset_before
    assert preset.extra_config == preset_extra_before


def test_apply_official_preset_matches_common_function() -> None:
    current_config = TimetableDisplayConfig(
        show_destination=False,
        train_type_colors={1: "AABBCC"},
    )
    preset = Preset(
        "compatibility-preset",
        "互換性テスト",
        None,
        TimetableDisplayConfig(show_destination=True),
    )

    common_result = preset_settings.apply_preset(current_config, preset)
    official_result = preset_settings.apply_official_preset(
        current_config,
        preset,
    )

    assert official_result == common_result


def test_apply_preset_uses_same_rules_for_official_and_user_presets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    official_dir = tmp_path / "official"
    monkeypatch.setattr(
        preset_settings,
        "_OFFICIAL_PRESETS_DIR",
        official_dir,
    )
    _write_official_file(
        official_dir,
        "official.json",
        {
            "version": 2,
            "presets": [
                {
                    "id": "official-preset",
                    "name": "公式",
                    "base_preset_id": None,
                    "config": {
                        "show_destination": True,
                        "title_font_size": 20,
                    },
                }
            ],
        },
    )
    official_preset = load_official_presets()[0]

    user_path = tmp_path / "user.oud2"
    user_path.touch()
    save_presets(
        user_path,
        [
            Preset(
                "user-preset",
                "ユーザー",
                None,
                TimetableDisplayConfig(
                    show_destination=True,
                    title_font_size=20,
                ),
            )
        ],
    )
    user_preset = load_presets(user_path)[0]

    current_config = TimetableDisplayConfig(
        show_destination=False,
        train_type_colors={3: "AABBCC"},
    )
    official_result = preset_settings.apply_preset(
        current_config,
        official_preset,
    )
    user_result = preset_settings.apply_preset(current_config, user_preset)

    assert official_result.show_destination is True
    assert user_result.show_destination is True
    assert official_result.title_font_size == user_result.title_font_size == 20
    assert (
        official_result.train_type_colors
        == user_result.train_type_colors
        == {3: "AABBCC"}
    )


def test_load_official_presets_from_one_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    _write_official_file(
        tmp_path,
        "keio.json",
        {
            "version": 2,
            "presets": [_official_preset("keio-standard", "京王標準")],
        },
    )

    loaded = load_official_presets()

    assert isinstance(loaded, list)
    assert loaded == [
        Preset("keio-standard", "京王標準", None, TimetableDisplayConfig())
    ]
    assert all(isinstance(preset, Preset) for preset in loaded)


def test_load_official_presets_preserves_unknown_config_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    entry = _official_preset("future-option", "将来設定")
    entry["config"] = {"future_display_option": {"enabled": True}}
    _write_official_file(
        tmp_path,
        "future.json",
        {"version": 2, "presets": [entry]},
    )

    loaded = load_official_presets()[0]

    assert loaded.extra_config == {
        "future_display_option": {"enabled": True}
    }
    assert not hasattr(loaded.config, "future_display_option")


def test_load_official_presets_from_multiple_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    _write_official_file(
        tmp_path,
        "keio.json",
        {
            "version": 2,
            "presets": [_official_preset("keio-standard", "京王標準")],
        },
    )
    _write_official_file(
        tmp_path,
        "jr_east.json",
        {
            "version": 2,
            "presets": [_official_preset("jr-east-standard", "JR東日本標準")],
        },
    )

    loaded = load_official_presets()

    assert [preset.id for preset in loaded] == [
        "jr-east-standard",
        "keio-standard",
    ]


def test_load_official_presets_uses_filename_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    _write_official_file(
        tmp_path,
        "z-last.json",
        {
            "version": 2,
            "presets": [_official_preset("last", "最後")],
        },
    )
    _write_official_file(
        tmp_path,
        "a-first.json",
        {
            "version": 2,
            "presets": [_official_preset("first", "最初")],
        },
    )

    assert [preset.id for preset in load_official_presets()] == [
        "first",
        "last",
    ]


def test_load_official_presets_rejects_invalid_json_format(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    _write_official_file(
        tmp_path,
        "invalid.json",
        {"version": 2, "presets": "invalid"},
    )

    with pytest.raises(ValueError):
        load_official_presets()


def test_load_official_presets_rejects_unsupported_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    _write_official_file(
        tmp_path,
        "future.json",
        {"version": 999, "presets": []},
    )

    with pytest.raises(ValueError, match="未対応"):
        load_official_presets()


def test_load_official_presets_rejects_duplicate_ids_across_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    for filename, name in (("a.json", "一つ目"), ("b.json", "二つ目")):
        _write_official_file(
            tmp_path,
            filename,
            {
                "version": 2,
                "presets": [_official_preset("duplicate", name)],
            },
        )

    with pytest.raises(ValueError, match="IDが重複"):
        load_official_presets()


def test_load_official_presets_rejects_duplicate_names_across_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    for filename, preset_id in (("a.json", "first"), ("b.json", "second")):
        _write_official_file(
            tmp_path,
            filename,
            {
                "version": 2,
                "presets": [_official_preset(preset_id, "同じ名前")],
            },
        )

    with pytest.raises(ValueError, match="名が重複"):
        load_official_presets()


def test_load_official_presets_error_includes_invalid_file_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    invalid_path = _write_official_file(
        tmp_path,
        "invalid.json",
        {"version": 2, "presets": "invalid"},
    )

    with pytest.raises(ValueError) as exc_info:
        load_official_presets()

    assert str(invalid_path) in str(exc_info.value)


def test_save_and_load_multiple_presets(oud2_path: Path) -> None:
    presets = [
        Preset("first", "標準", None, TimetableDisplayConfig()),
        Preset(
            "second",
            "行先非表示",
            "first",
            TimetableDisplayConfig(show_destination=False),
        ),
    ]

    save_presets(oud2_path, presets)

    assert load_presets(oud2_path) == presets


def test_direction_and_minute_highlight_settings_round_trip(
    oud2_path: Path,
) -> None:
    config = TimetableDisplayConfig(
        down_timetable_fill="ABCDEF",
        down_timetable_alt_fill="123456",
        train_type_minute_highlight_enabled={1: True, 2: False},
        train_type_minute_highlight_fills={1: "FFF2CC", 2: "E2F0D9"},
        show_up_destination_legend=False,
        show_down_destination_legend=True,
    )
    presets = [Preset("direction", "方向別設定", None, config)]

    save_presets(oud2_path, presets)
    loaded = load_presets(oud2_path)[0].config

    assert loaded.down_timetable_fill == "ABCDEF"
    assert loaded.down_timetable_alt_fill == "123456"
    default_config = TimetableDisplayConfig()
    assert (
        loaded.train_type_minute_highlight_enabled
        == default_config.train_type_minute_highlight_enabled
    )
    assert (
        loaded.train_type_minute_highlight_fills
        == default_config.train_type_minute_highlight_fills
    )
    assert loaded.show_up_destination_legend is False
    assert loaded.show_down_destination_legend is True


@pytest.mark.parametrize(
    "value",
    [
        "not-a-mapping",
        {"not-an-index": "invalid"},
        {"0": []},
    ],
    ids=["wrong-container", "invalid-index", "invalid-item"],
)
@pytest.mark.parametrize(
    "field_name",
    sorted(preset_settings._TRAIN_TYPE_CONFIG_FIELDS),
)
def test_invalid_train_type_config_fields_are_ignored_when_loading(
    oud2_path: Path,
    field_name: str,
    value: object,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config[field_name] = value
    _write_single_preset(oud2_path, config)

    loaded = load_presets(oud2_path)[0].config

    assert getattr(loaded, field_name) == getattr(
        TimetableDisplayConfig(),
        field_name,
    )


def test_presets_are_separated_by_oud2_path(tmp_path: Path) -> None:
    first_path = tmp_path / "first.oud2"
    second_path = tmp_path / "second.oud2"
    first_path.touch()
    second_path.touch()

    save_presets(
        first_path,
        [Preset("one", "一つ目", None, TimetableDisplayConfig())],
    )
    save_presets(
        second_path,
        [Preset("two", "二つ目", None, TimetableDisplayConfig())],
    )

    assert load_presets(first_path)[0].id == "one"
    assert load_presets(second_path)[0].id == "two"
    assert (tmp_path / "first.oud2.presets.json").exists()
    assert (tmp_path / "second.oud2.presets.json").exists()


def test_load_returns_empty_when_file_does_not_exist(
    oud2_path: Path,
) -> None:
    assert load_presets(oud2_path) == []


def test_invalid_json_is_rejected_and_not_overwritten(
    oud2_path: Path,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    path.write_text("{invalid", encoding="utf-8")

    with pytest.raises(ValueError, match="読み込めません"):
        load_presets(oud2_path)
    with pytest.raises(ValueError, match="読み込めません"):
        save_presets(oud2_path, [])

    assert path.read_text(encoding="utf-8") == "{invalid"


def test_version_two_is_accepted(oud2_path: Path) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    path.write_text(
        json.dumps({"version": 2, "presets": []}),
        encoding="utf-8",
    )

    assert load_presets(oud2_path) == []


def test_version_one_is_rejected_without_overwriting_existing_file(
    oud2_path: Path,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    original_text = json.dumps({"version": 1, "presets": []})
    path.write_text(original_text, encoding="utf-8")

    with pytest.raises(ValueError, match="未対応"):
        load_presets(oud2_path)
    with pytest.raises(ValueError, match="未対応"):
        save_presets(oud2_path, [])

    assert path.read_text(encoding="utf-8") == original_text


@pytest.mark.parametrize("version", ["2", True, 2.0])
def test_non_integer_version_is_rejected(
    oud2_path: Path,
    version: object,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    path.write_text(
        json.dumps({"version": version, "presets": []}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_unsupported_version_is_rejected(oud2_path: Path) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    path.write_text(
        json.dumps({"version": 999, "presets": []}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="未対応"):
        load_presets(oud2_path)
    with pytest.raises(ValueError, match="未対応"):
        save_presets(oud2_path, [])


@pytest.mark.parametrize(
    "entries",
    [
        [
            {
                "id": "duplicate",
                "name": "一つ目",
                "base_preset_id": None,
                "config": asdict(TimetableDisplayConfig()),
            },
            {
                "id": "duplicate",
                "name": "二つ目",
                "base_preset_id": None,
                "config": asdict(TimetableDisplayConfig()),
            },
        ],
        [
            {
                "id": "incomplete",
                "name": "不完全",
                "base_preset_id": None,
                "config": [],
            }
        ],
    ],
)
def test_invalid_preset_data_is_rejected(
    oud2_path: Path,
    entries: list[dict],
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    path.write_text(
        json.dumps({"version": 2, "presets": entries}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_missing_display_config_field_uses_default(
    oud2_path: Path,
) -> None:
    config = asdict(TimetableDisplayConfig(show_destination=False))
    del config["title_font_size"]
    del config["minute_color_mode"]
    _write_single_preset(oud2_path, config)

    loaded = load_presets(oud2_path)[0].config

    assert loaded.title_font_size == TimetableDisplayConfig().title_font_size
    assert loaded.show_destination is False
    assert loaded.up_header_text == "上り"
    assert loaded.down_header_text == "下り"
    assert loaded.minute_color_mode == "custom"


def test_preset_rejects_non_string_minute_color_mode(
    oud2_path: Path,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config["minute_color_mode"] = 1
    _write_single_preset(oud2_path, config)

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_missing_direction_header_text_uses_defaults_in_old_preset(
    oud2_path: Path,
) -> None:
    config = asdict(TimetableDisplayConfig())
    del config["up_header_text"]
    del config["down_header_text"]
    _write_single_preset(oud2_path, config)

    loaded = load_presets(oud2_path)[0].config

    assert loaded.up_header_text == "上り"
    assert loaded.down_header_text == "下り"


def test_official_preset_direction_header_text_round_trip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(preset_settings, "_OFFICIAL_PRESETS_DIR", tmp_path)
    _write_official_file(
        tmp_path,
        "direction-labels.json",
        {
            "version": 2,
            "presets": [
                {
                    "id": "direction-labels",
                    "name": "方向表示",
                    "base_preset_id": None,
                    "config": {
                        "up_header_text": "北行",
                        "down_header_text": "南行",
                    },
                }
            ],
        },
    )

    loaded = load_official_presets()[0]

    assert loaded.config.up_header_text == "北行"
    assert loaded.config.down_header_text == "南行"


def test_unknown_display_config_fields_are_preserved(
    oud2_path: Path,
) -> None:
    config = asdict(TimetableDisplayConfig(show_destination=False))
    unknown_config = {
        "future_text": "unused",
        "future_number": 42.5,
        "future_boolean": True,
        "future_null": None,
        "future_array": ["item", 42, False, None],
        "future_object": {"nested": "value", "items": [1, None]},
    }
    config.update(unknown_config)
    _write_single_preset(oud2_path, config)

    loaded_preset = load_presets(oud2_path)[0]

    assert loaded_preset.extra_config == unknown_config
    assert loaded_preset.config.show_destination is False
    assert all(
        not hasattr(loaded_preset.config, name)
        for name in unknown_config
    )

    save_presets(oud2_path, [loaded_preset])
    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )
    saved_config = json.loads(
        presets_path.read_text(encoding="utf-8")
    )["presets"][0]["config"]
    assert all(
        saved_config[name] == value
        for name, value in unknown_config.items()
    )

    reloaded_preset = load_presets(oud2_path)[0]
    assert reloaded_preset.extra_config == unknown_config
    assert reloaded_preset.config.show_destination is False


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({1, 2}, id="set"),
        pytest.param(datetime(2026, 1, 1), id="datetime"),
    ],
)
def test_extra_config_rejects_unsupported_values(
    oud2_path: Path,
    value: object,
) -> None:
    _assert_invalid_extra_config_preserves_file(oud2_path, value)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="positive-infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
    ],
)
def test_extra_config_rejects_non_finite_floats(
    oud2_path: Path,
    value: float,
) -> None:
    _assert_invalid_extra_config_preserves_file(oud2_path, value)


def test_extra_config_rejects_nested_unsupported_values(
    oud2_path: Path,
) -> None:
    _assert_invalid_extra_config_preserves_file(
        oud2_path,
        {"nested": ["valid", {"unsupported": {1, 2}}]},
    )


def test_extra_config_rejects_non_string_nested_dict_keys(
    oud2_path: Path,
) -> None:
    _assert_invalid_extra_config_preserves_file(
        oud2_path,
        {"nested": {1: "not a JSON object key"}},
    )


def test_extra_config_rejects_circular_references(
    oud2_path: Path,
) -> None:
    value: list[object] = []
    value.append(value)

    _assert_invalid_extra_config_preserves_file(oud2_path, value)


def test_extra_config_rejects_excessive_nesting(
    oud2_path: Path,
) -> None:
    value: object = None
    for _ in range(preset_settings._MAX_PRESET_JSON_DEPTH + 1):
        value = [value]

    _assert_invalid_extra_config_preserves_file(oud2_path, value)


def test_known_config_fields_take_precedence_over_extra_config(
    oud2_path: Path,
) -> None:
    config = TimetableDisplayConfig(
        show_destination=False,
        train_type_colors={0: "000000"},
    )
    preset = Preset(
        "known-wins",
        "既知設定優先",
        None,
        config,
        extra_config={
            "show_destination": True,
            "train_type_colors": {"0": "FFFFFF"},
            "future_display_option": "preserved",
        },
    )

    save_presets(oud2_path, [preset])
    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )
    saved_config = json.loads(
        presets_path.read_text(encoding="utf-8")
    )["presets"][0]["config"]

    assert saved_config["show_destination"] is False
    assert "train_type_colors" not in saved_config
    assert saved_config["future_display_option"] == "preserved"
    assert config.show_destination is False
    assert config.train_type_colors == {0: "000000"}


def test_unknown_top_level_key_is_rejected(oud2_path: Path) -> None:
    path = _write_single_preset(
        oud2_path,
        asdict(TimetableDisplayConfig()),
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    document["future_top_level"] = True
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_unknown_preset_key_is_rejected(oud2_path: Path) -> None:
    path = _write_single_preset(
        oud2_path,
        asdict(TimetableDisplayConfig()),
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    document["presets"][0]["future_preset_field"] = True
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_missing_nested_border_fields_use_defaults(
    oud2_path: Path,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config["title_border"] = {"top": {"enabled": True}}
    _write_single_preset(oud2_path, config)

    loaded = load_presets(oud2_path)[0].config

    assert loaded.title_border.top.enabled is True
    assert loaded.title_border.top.color == "000000"
    assert loaded.title_border.top.style == "thin"
    assert loaded.title_border.bottom == BorderSideConfig()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title_border", {"future_border_side": {}}),
        ("title_border", {"top": {"future_side_option": "unused"}}),
        ("train_separator", {"future_side_option": "unused"}),
    ],
)
def test_unknown_border_config_and_side_fields_are_rejected(
    oud2_path: Path,
    field: str,
    value: object,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config[field] = value
    _write_single_preset(oud2_path, config)

    with pytest.raises(ValueError):
        load_presets(oud2_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title_font_size", "14"),
        ("title_border", {"top": {"enabled": "true"}}),
    ],
)
def test_known_display_config_type_mismatch_is_rejected(
    oud2_path: Path,
    field: str,
    value: object,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config[field] = value
    _write_single_preset(oud2_path, config)

    with pytest.raises(ValueError):
        load_presets(oud2_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title_font_color", "#AABBCC"),
        ("legend_row_height", 101),
        ("show_destination", 1),
        ("minute_color_mode", "invalid"),
        ("title_border", {"top": {"style": "invalid"}}),
    ],
)
def test_common_config_validation_rejects_invalid_values_on_load(
    oud2_path: Path,
    field: str,
    value: object,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config[field] = value
    _write_single_preset(oud2_path, config)

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_load_normalizes_lowercase_config_color(
    oud2_path: Path,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config["title_font_color"] = "a1b2c3"
    _write_single_preset(oud2_path, config)

    loaded = load_presets(oud2_path)[0].config

    assert loaded.title_font_color == "A1B2C3"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (24, 24.0),
        (24.2, 24.2),
    ],
)
def test_float_config_accepts_integer_and_float(
    oud2_path: Path,
    value: int | float,
    expected: float,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config["legend_row_height"] = value
    _write_single_preset(oud2_path, config)

    loaded = load_presets(oud2_path)[0].config

    assert loaded.legend_row_height == expected
    assert type(loaded.legend_row_height) is float


@pytest.mark.parametrize(
    "value",
    [
        True,
        "24",
    ],
)
def test_float_config_rejects_invalid_value(
    oud2_path: Path,
    value: object,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config["legend_row_height"] = value
    _write_single_preset(oud2_path, config)

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_int_config_rejects_float_value(oud2_path: Path) -> None:
    config = asdict(TimetableDisplayConfig())
    config["title_font_size"] = 14.5
    _write_single_preset(oud2_path, config)

    with pytest.raises(ValueError):
        load_presets(oud2_path)


def test_empty_display_config_loads_defaults(oud2_path: Path) -> None:
    _write_single_preset(oud2_path, {})

    assert load_presets(oud2_path)[0].config == TimetableDisplayConfig()


def test_save_accepts_existing_preset_with_missing_and_unknown_fields(
    oud2_path: Path,
) -> None:
    existing_config = asdict(TimetableDisplayConfig(show_destination=False))
    del existing_config["title_font_size"]
    existing_config["future_display_option"] = True
    _write_single_preset(oud2_path, existing_config)

    presets = load_presets(oud2_path)
    presets.append(
        Preset("new-preset", "新規", None, TimetableDisplayConfig())
    )

    save_presets(oud2_path, presets)
    loaded = load_presets(oud2_path)

    assert [preset.id for preset in loaded] == [
        "test-preset",
        "new-preset",
    ]
    assert loaded[0].config.title_font_size == 14
    assert loaded[0].config.show_destination is False


@pytest.mark.parametrize(
    ("legacy_value", "expected"),
    [
        (True, "both"),
        (False, "none"),
    ],
)
def test_save_accepts_legacy_striped_train_fill(
    oud2_path: Path,
    legacy_value: bool,
    expected: str,
) -> None:
    config = asdict(TimetableDisplayConfig())
    config["striped_train_fill"] = legacy_value
    _write_single_preset(oud2_path, config)

    # 旧形式のbool値を新形式に変換して読み込める。
    presets = load_presets(oud2_path)
    assert presets[0].config.striped_train_fill == expected

    # 既存プリセットを保持したまま、新しいプリセットを追加する。
    presets.append(
        Preset(
            "new-preset",
            "新規プリセット",
            None,
            TimetableDisplayConfig(),
        )
    )
    save_presets(oud2_path, presets)

    # 保存されたJSONも新形式の文字列になっている。
    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )
    saved_data = json.loads(
        presets_path.read_text(encoding="utf-8")
    )

    assert (
        saved_data["presets"][0]["config"]["striped_train_fill"]
        == expected
    )

    # 再読み込みしても既存プリセットが保持されている。
    loaded = load_presets(oud2_path)

    assert [preset.id for preset in loaded] == [
        "test-preset",
        "new-preset",
    ]
    assert loaded[0].config.striped_train_fill == expected


@pytest.mark.parametrize(
    "value",
    [
        "none",
        "both",
        "metadata",
        "minute",
    ],
)
def test_striped_train_fill_round_trip(
    oud2_path: Path,
    value: str,
) -> None:
    config = TimetableDisplayConfig(
        striped_train_fill=value,
    )
    presets = [
        Preset("striped", "時間帯背景色", None, config)
    ]

    save_presets(oud2_path, presets)
    loaded = load_presets(oud2_path)

    assert len(loaded) == 1
    assert loaded[0].config.striped_train_fill == value
    

def test_invalid_data_is_rejected_before_save(oud2_path: Path) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    original = {
        "version": 2,
        "presets": [
            {
                "id": "existing",
                "name": "既存",
                "base_preset_id": None,
                "config": asdict(TimetableDisplayConfig()),
            }
        ],
    }
    original_text = json.dumps(original, ensure_ascii=False)
    path.write_text(original_text, encoding="utf-8")

    duplicate_presets = [
        Preset("duplicate", "一つ目", None, TimetableDisplayConfig()),
        Preset("duplicate", "二つ目", None, TimetableDisplayConfig()),
    ]
    with pytest.raises(ValueError, match="重複"):
        save_presets(oud2_path, duplicate_presets)

    assert path.read_text(encoding="utf-8") == original_text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title_font_color", "#AABBCC"),
        ("legend_row_height", 101),
        ("minute_color_mode", "invalid"),
        ("title_border", {"top": {"color": "#000000"}}),
    ],
)
def test_common_config_validation_rejects_invalid_values_before_save(
    oud2_path: Path,
    field: str,
    value: object,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    original_text = json.dumps({"version": 2, "presets": []})
    path.write_text(original_text, encoding="utf-8")

    config = TimetableDisplayConfig()
    setattr(config, field, value)
    preset = Preset("invalid", "不正な設定", None, config)

    with pytest.raises(ValueError):
        save_presets(oud2_path, [preset])

    assert path.read_text(encoding="utf-8") == original_text
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_save_normalizes_lowercase_color_and_integer_float_field(
    oud2_path: Path,
) -> None:
    config = TimetableDisplayConfig(
        title_font_color="a1b2c3",
        legend_row_height=24,
    )

    save_presets(
        oud2_path,
        [Preset("normalized", "正規化", None, config)],
    )

    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    saved_config = json.loads(path.read_text(encoding="utf-8"))[
        "presets"
    ][0]["config"]
    assert saved_config["title_font_color"] == "A1B2C3"
    assert saved_config["legend_row_height"] == 24.0
    assert type(saved_config["legend_row_height"]) is float
    assert config.title_font_color == "a1b2c3"
    assert type(config.legend_row_height) is int


def test_presets_do_not_change_station_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.application import station_alias_settings

    station_settings_path = tmp_path / "settings" / "station_aliases.json"
    monkeypatch.setattr(
        station_alias_settings,
        "_get_settings_path",
        lambda: station_settings_path,
    )
    oud2_path = tmp_path / "railway.oud2"
    oud2_path.touch()

    station_alias_settings.save_station_settings(
        oud2_path,
        {"仙台": "仙"},
        TimetableDisplayConfig(show_destination=False),
    )
    save_presets(
        oud2_path,
        [Preset("preset-1", "設定", None, TimetableDisplayConfig())],
    )

    assert station_alias_settings.load_station_aliases(oud2_path) == {
        "仙台": "仙"
    }
    assert (
        station_alias_settings.load_display_config(oud2_path).show_destination
        is False
    )

def test_save_fails_when_parent_directory_creation_fails(
    oud2_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_mkdir(*args: object, **kwargs: object) -> None:
        raise OSError("directory creation failed")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)

    with pytest.raises(ValueError, match="保存できません"):
        save_presets(
            oud2_path,
            [Preset("test", "テスト", None, TimetableDisplayConfig())],
        )

def test_save_fails_when_replace_fails_and_preserves_original(
    oud2_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    original_text = json.dumps(
        {
            "version": 2,
            "presets": [],
        }
    )
    path.write_text(original_text, encoding="utf-8")

    def fail_replace(self: Path, target: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)

    with pytest.raises(ValueError, match="保存できません"):
        save_presets(
            oud2_path,
            [Preset("test", "テスト", None, TimetableDisplayConfig())],
        )

    assert path.read_text(encoding="utf-8") == original_text
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_save_fails_when_json_write_fails(
    oud2_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")
    original_text = json.dumps(
        {"version": 2, "presets": []}
    )
    path.write_text(original_text, encoding="utf-8")

    def fail_dump(*args: object, **kwargs: object) -> None:
        raise OSError("write failed")

    monkeypatch.setattr(json, "dump", fail_dump)

    with pytest.raises(ValueError, match="保存できません"):
        save_presets(
            oud2_path,
            [Preset("test", "テスト", None, TimetableDisplayConfig())],
        )

    assert path.read_text(encoding="utf-8") == original_text
    assert list(path.parent.glob(f".{path.name}.*.tmp")) == []


def test_load_presets_error_includes_file_path(tmp_path):
    oud2_path = tmp_path / "test.oud2"
    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )

    presets_path.write_text(
        '{"version": 2, "presets": "invalid"}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as exc_info:
        load_presets(oud2_path)

    assert str(presets_path) in str(exc_info.value)


def test_load_presets_does_not_duplicate_file_path_in_error(
    tmp_path,
    monkeypatch,
):
    oud2_path = tmp_path / "test.oud2"
    presets_path = oud2_path.with_name(
        f"{oud2_path.name}.presets.json"
    )

    presets_path.write_text("{}", encoding="utf-8")

    original_open = Path.open

    def fail_open(self, *args, **kwargs):
        if self == presets_path:
            raise OSError("テスト用の読み込みエラー")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_open)

    with pytest.raises(ValueError) as exc_info:
        load_presets(oud2_path)

    message = str(exc_info.value)

    assert str(presets_path) in message
    assert message.count(str(presets_path)) == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX環境限定")
def test_new_preset_file_uses_normal_creation_permissions(
    oud2_path: Path,
) -> None:
    # umaskを一時的に027に設定する。
    original_umask = os.umask(0o027)

    try:
        save_presets(
            oud2_path,
            [Preset("test", "テスト", None, TimetableDisplayConfig())],
        )
    finally:
        os.umask(original_umask)

    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")

    assert stat.S_IMODE(path.stat().st_mode) == 0o640


@pytest.mark.skipif(os.name != "posix", reason="POSIX環境限定")
def test_save_preserves_existing_preset_file_permissions(
    oud2_path: Path,
) -> None:
    path = oud2_path.with_name(f"{oud2_path.name}.presets.json")

    save_presets(
        oud2_path,
        [Preset("first", "最初", None, TimetableDisplayConfig())],
    )

    # 既存ファイルの権限を640に設定する。
    path.chmod(0o640)

    save_presets(
        oud2_path,
        [
            Preset(
                "second",
                "更新後",
                None,
                TimetableDisplayConfig(),
            )
        ],
    )

    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert load_presets(oud2_path)[0].id == "second"


@pytest.mark.parametrize(
    ("target", "value"),
    [
        ("name", "a\ud800"),
        ("up_header_text", "a\u0001"),
        ("title_font_name", "\ud800"),
        ("unknown_item", "\ud800"),
    ],
)
def test_load_presets_json_rejects_unsafe_characters(
    target: str,
    value: str,
) -> None:
    preset = {"id": "a", "name": "a", "base_preset_id": None, "config": {}}
    if target == "name":
        preset["name"] = value
    else:
        preset["config"][target] = value
    data = json.dumps({"version": 2, "presets": [preset]})

    with pytest.raises(ValueError):
        preset_settings.load_presets_json(data)


def _preset(preset_id: str, name: str, **extra) -> preset_settings.Preset:
    return preset_settings.Preset(
        id=preset_id,
        name=name,
        base_preset_id=None,
        config=preset_settings.TimetableDisplayConfig(),
        extra_config=extra,
    )


def test_load_presets_file_reads_any_file_name(tmp_path) -> None:
    path = tmp_path / "デザイン.json"
    path.write_text(
        preset_settings.presets_to_json([_preset("a", "昼")]),
        encoding="utf-8",
    )

    assert [p.name for p in preset_settings.load_presets_file(path)] == ["昼"]
    with pytest.raises(ValueError):
        preset_settings.load_presets_file(tmp_path / "missing.json")


def test_merge_presets_renames_duplicates() -> None:
    merged = preset_settings.merge_presets(
        [_preset("a", "昼"), _preset("b", "昼 (2)")],
        [_preset("a", "昼")],
    )

    assert merged[-1].name == "昼 (3)"
    assert len({preset.id for preset in merged}) == 3


def test_overwrite_preset_keeps_identity_and_unknown_items() -> None:
    config = preset_settings.TimetableDisplayConfig(title_font_name="New")
    presets = [_preset("a", "昼", unknown=1), _preset("b", "夜")]

    result = preset_settings.overwrite_preset(presets, "a", config)

    assert (result[0].id, result[0].name) == ("a", "昼")
    assert result[0].extra_config == {"unknown": 1}
    assert result[0].config.title_font_name == "New"
    assert result[1] is presets[1]
    with pytest.raises(ValueError):
        preset_settings.overwrite_preset(presets, "none", config)


def test_save_presets_rejects_oversized_file(tmp_path) -> None:
    oud2_path = tmp_path / "line.oud2"
    preset_settings.save_presets(oud2_path, [_preset("a", "昼")])
    saved = (tmp_path / "line.oud2.presets.json").read_bytes()

    with pytest.raises(ValueError):
        preset_settings.save_presets(
            oud2_path,
            [_preset("a", "昼", unknown="x" * (1024 * 1024))],
        )

    assert (tmp_path / "line.oud2.presets.json").read_bytes() == saved


def test_rename_preset_keeps_other_values() -> None:
    presets = [_preset("a", "昼", unknown=1), _preset("b", "夜")]

    result = preset_settings.rename_preset(presets, "a", " 朝 ")

    assert (result[0].id, result[0].name) == ("a", "朝")
    assert result[0].extra_config == {"unknown": 1}
    assert result[1] is presets[1]


@pytest.mark.parametrize(
    ("preset_id", "name"),
    [("a", "  "), ("a", "夜"), ("none", "朝")],
)
def test_rename_preset_rejects_invalid_request(
    preset_id: str,
    name: str,
) -> None:
    presets = [_preset("a", "昼"), _preset("b", "夜")]

    with pytest.raises(ValueError):
        preset_settings.rename_preset(presets, preset_id, name)


def test_delete_preset_removes_only_target() -> None:
    presets = [_preset("a", "昼"), _preset("b", "夜")]

    assert preset_settings.delete_preset(presets, "a") == [presets[1]]
    with pytest.raises(ValueError):
        preset_settings.delete_preset(presets, "none")
