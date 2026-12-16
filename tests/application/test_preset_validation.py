from __future__ import annotations

import copy
import math
from dataclasses import FrozenInstanceError, asdict, fields
from typing import get_args, get_type_hints

import pytest

from src.application import preset_settings
from src.application.preset_validation import (
    BORDER_STYLE_CHOICES,
    CONFIG_FIELD_RULES,
    DESTINATION_FONT_MODE_CHOICES,
    FONT_SIZE_MAX,
    FONT_SIZE_MIN,
    HOUR_COLUMN_MODE_CHOICES,
    LEGEND_ROW_HEIGHT_MAX,
    LEGEND_ROW_HEIGHT_MIN,
    METADATA_ORDER_CHOICES,
    MINUTE_COLOR_MODE_CHOICES,
    MINUTE_FONT_MODE_CHOICES,
    STRIPED_TRAIN_FILL_CHOICES,
    TRAIN_COLUMN_WIDTH_MAX,
    TRAIN_COLUMN_WIDTH_MIN,
    TRAIN_ROW_HEIGHT_MAX,
    TRAIN_ROW_HEIGHT_MIN,
    TRAIN_TYPE_FONT_MODE_CHOICES,
    TYPE_ONLY_FIELDS,
    FieldRule,
    validate_border,
    validate_border_side,
    validate_choice,
    validate_color,
    validate_config_field,
    validate_float,
    validate_int,
    validate_version,
)
from src.timetable.display_config import (
    BorderConfig,
    BorderSideConfig,
    TimetableDisplayConfig,
)


EXPECTED_COLOR_FIELDS = {
    "title_fill",
    "title_font_color",
    "header_fill",
    "up_header_fill",
    "down_header_fill",
    "header_font_color",
    "timetable_fill",
    "timetable_alt_fill",
    "up_timetable_fill",
    "up_timetable_alt_fill",
    "down_timetable_fill",
    "down_timetable_alt_fill",
    "timetable_border_color",
    "hour_fill",
    "hour_font_color",
    "train_fill",
    "train_font_color",
    "minute_font_color",
    "destination_font_color",
    "train_type_font_color",
    "legend_label_fill",
    "legend_fill",
    "legend_font_color",
    "legend_label_font_color",
}

EXPECTED_NUMERIC_FIELDS = {
    "title_font_size",
    "header_font_size",
    "hour_font_size",
    "metadata_font_size",
    "minute_font_size",
    "destination_font_size",
    "train_type_font_size",
    "legend_font_size",
    "legend_label_font_size",
    "train_column_width",
    "train_upper_row_height",
    "train_lower_row_height",
    "legend_row_height",
}

EXPECTED_CHOICE_FIELDS = {
    "destination_position",
    "train_type_position",
    "metadata_order",
    "hour_column_mode",
    "striped_train_fill",
    "destination_font_mode",
    "train_type_font_mode",
    "minute_font_mode",
    "minute_color_mode",
}

EXPECTED_BORDER_FIELDS = {
    "title_border",
    "header_border",
    "hour_border",
    "train_border",
    "legend_border",
}

EXPECTED_BORDER_SIDE_FIELDS = {"train_separator"}

EXPECTED_NULLABLE_COLOR_FIELDS = {
    "title_fill",
    "header_fill",
    "up_header_fill",
    "down_header_fill",
    "hour_fill",
    "train_fill",
    "minute_font_color",
    "destination_font_color",
    "train_type_font_color",
}


def _annotation_parts(annotation: object) -> tuple[object, bool]:
    arguments = get_args(annotation)
    if type(None) not in arguments:
        return annotation, False
    non_none = tuple(item for item in arguments if item is not type(None))
    assert len(non_none) == 1
    return non_none[0], True


def test_field_rules_reference_real_fields_and_exclude_six() -> None:
    config_fields = {item.name for item in fields(TimetableDisplayConfig)}
    ruled_fields = set(CONFIG_FIELD_RULES)
    excluded_fields = preset_settings._TRAIN_TYPE_CONFIG_FIELDS

    assert ruled_fields <= config_fields
    assert ruled_fields.isdisjoint(excluded_fields)
    assert TYPE_ONLY_FIELDS.isdisjoint(excluded_fields)
    assert not ruled_fields.intersection(TYPE_ONLY_FIELDS)
    fields_by_kind = {
        kind: {
            name
            for name, rule in CONFIG_FIELD_RULES.items()
            if rule.kind == kind
        }
        for kind in ("color", "int", "float", "choice", "border", "border_side")
    }
    assert fields_by_kind["color"] == EXPECTED_COLOR_FIELDS
    assert fields_by_kind["int"] | fields_by_kind["float"] == EXPECTED_NUMERIC_FIELDS
    assert fields_by_kind["choice"] == EXPECTED_CHOICE_FIELDS
    assert fields_by_kind["border"] == EXPECTED_BORDER_FIELDS
    assert fields_by_kind["border_side"] == EXPECTED_BORDER_SIDE_FIELDS


def test_all_config_fields_are_classified_exactly_once() -> None:
    config_fields = {item.name for item in fields(TimetableDisplayConfig)}
    excluded_fields = preset_settings._TRAIN_TYPE_CONFIG_FIELDS
    categories = (
        set(CONFIG_FIELD_RULES),
        set(TYPE_ONLY_FIELDS),
        set(excluded_fields),
    )

    assert categories[0].isdisjoint(categories[1])
    assert categories[0].isdisjoint(categories[2])
    assert categories[1].isdisjoint(categories[2])
    assert categories[0] | categories[1] | categories[2] == config_fields
    assert "timetable_border_width" in TYPE_ONLY_FIELDS
    assert "timetable_border_width" not in CONFIG_FIELD_RULES


def test_field_rules_match_numeric_types_and_noneability() -> None:
    annotations = get_type_hints(TimetableDisplayConfig)
    nullable_colors = EXPECTED_NULLABLE_COLOR_FIELDS
    nullable_numbers = {"destination_font_size", "train_type_font_size"}

    for field_name in EXPECTED_NUMERIC_FIELDS:
        rule = CONFIG_FIELD_RULES[field_name]
        base_type, allows_none = _annotation_parts(annotations[field_name])
        assert rule.kind == ("int" if base_type is int else "float")
        assert rule.allow_none is (field_name in nullable_numbers)
        assert allows_none is rule.allow_none

    for field_name in EXPECTED_COLOR_FIELDS:
        rule = CONFIG_FIELD_RULES[field_name]
        base_type, allows_none = _annotation_parts(annotations[field_name])
        assert rule.kind == "color"
        assert base_type is str
        assert rule.allow_none is (field_name in nullable_colors)
        assert allows_none is rule.allow_none

    for field_name in EXPECTED_CHOICE_FIELDS:
        base_type, allows_none = _annotation_parts(annotations[field_name])
        assert CONFIG_FIELD_RULES[field_name].kind == "choice"
        assert base_type is str
        assert not allows_none

    for field_name in EXPECTED_BORDER_FIELDS:
        assert annotations[field_name] is BorderConfig
        assert not CONFIG_FIELD_RULES[field_name].allow_none
    assert annotations["train_separator"] is BorderSideConfig
    assert not CONFIG_FIELD_RULES["train_separator"].allow_none

    assert CONFIG_FIELD_RULES["train_column_width"].minimum == TRAIN_COLUMN_WIDTH_MIN
    assert CONFIG_FIELD_RULES["train_column_width"].maximum == TRAIN_COLUMN_WIDTH_MAX
    assert CONFIG_FIELD_RULES["train_upper_row_height"].minimum == TRAIN_ROW_HEIGHT_MIN
    assert CONFIG_FIELD_RULES["train_upper_row_height"].maximum == TRAIN_ROW_HEIGHT_MAX
    assert CONFIG_FIELD_RULES["train_lower_row_height"].minimum == TRAIN_ROW_HEIGHT_MIN
    assert CONFIG_FIELD_RULES["train_lower_row_height"].maximum == TRAIN_ROW_HEIGHT_MAX
    assert CONFIG_FIELD_RULES["legend_row_height"].minimum == LEGEND_ROW_HEIGHT_MIN
    assert CONFIG_FIELD_RULES["legend_row_height"].maximum == LEGEND_ROW_HEIGHT_MAX
    for field_name in (
        "title_font_size",
        "header_font_size",
        "hour_font_size",
        "metadata_font_size",
        "minute_font_size",
        "destination_font_size",
        "train_type_font_size",
        "legend_font_size",
        "legend_label_font_size",
    ):
        assert CONFIG_FIELD_RULES[field_name].minimum == FONT_SIZE_MIN
        assert CONFIG_FIELD_RULES[field_name].maximum == FONT_SIZE_MAX


def test_type_only_fields_are_validated_by_declared_types() -> None:
    defaults = asdict(TimetableDisplayConfig())
    for field_name in TYPE_ONLY_FIELDS:
        assert validate_config_field(
            field_name,
            defaults[field_name],
        ) == defaults[field_name]

    with pytest.raises(ValueError, match="title_font_name"):
        validate_config_field("title_font_name", 12)
    with pytest.raises(ValueError, match="show_destination"):
        validate_config_field("show_destination", 1)
    with pytest.raises(ValueError, match="timetable_border_width"):
        validate_config_field("timetable_border_width", False)
    with pytest.raises(ValueError, match="未定義"):
        validate_config_field("unknown_config_field", "value")
    assert validate_config_field(
        "timetable_border_width",
        "future-width",
    ) == "future-width"


def test_default_display_config_passes_rules() -> None:
    defaults = asdict(TimetableDisplayConfig())
    excluded_fields = preset_settings._TRAIN_TYPE_CONFIG_FIELDS

    for field_name, value in defaults.items():
        if field_name not in excluded_fields:
            assert validate_config_field(field_name, value) == value


def test_validation_definitions_are_read_only() -> None:
    with pytest.raises(TypeError):
        CONFIG_FIELD_RULES["title_font_size"] = FieldRule(
            kind="int"
        )  # type: ignore[index]
    with pytest.raises(AttributeError):
        TYPE_ONLY_FIELDS.add("new_field")  # type: ignore[attr-defined]
    with pytest.raises(FrozenInstanceError):
        CONFIG_FIELD_RULES["title_font_size"].kind = "float"  # type: ignore[misc]


def test_validate_color_normalizes_hex_and_rejects_invalid_inputs() -> None:
    assert validate_color("a1B2c3", field_name="sample_color") == "A1B2C3"

    for value in ("#AABBCC", "", "ABCDE", "AABBCCDD", "GGGGGG", 123, True):
        with pytest.raises(ValueError, match="sample_color"):
            validate_color(value, field_name="sample_color")


def test_validate_color_respects_none_policy() -> None:
    assert validate_color(
        None,
        field_name="optional_color",
        allow_none=True,
    ) is None
    with pytest.raises(ValueError, match="required_color"):
        validate_color(None, field_name="required_color")


def test_validation_errors_include_field_name_and_reason() -> None:
    with pytest.raises(ValueError) as error:
        validate_color("#AABBCC", field_name="title_font_color")

    assert "title_font_color:" in str(error.value)
    assert "6桁の16進文字列" in str(error.value)


def test_validate_int_checks_bounds_and_types() -> None:
    assert validate_int(6, field_name="font_size", minimum=6, maximum=72) == 6
    assert validate_int(72, field_name="font_size", minimum=6, maximum=72) == 72

    for value in (5, 73, True, 7.0, "7"):
        with pytest.raises(ValueError, match="font_size"):
            validate_int(value, field_name="font_size", minimum=6, maximum=72)


def test_validate_float_checks_bounds_types_and_finiteness() -> None:
    assert validate_float(
        1,
        field_name="width",
        minimum=1,
        maximum=50,
    ) == 1.0
    assert validate_float(
        49.5,
        field_name="width",
        minimum=1,
        maximum=50,
    ) == 49.5

    invalid_values = (
        0.99,
        50.01,
        True,
        "1.5",
        math.nan,
        math.inf,
        -math.inf,
        1e999,
        10**400,
    )
    for value in invalid_values:
        with pytest.raises(ValueError, match="width"):
            validate_float(
                value,
                field_name="width",
                minimum=1,
                maximum=50,
            )


def test_validate_number_allows_none_before_range_check() -> None:
    assert validate_int(
        None,
        field_name="optional_size",
        minimum=72,
        maximum=6,
        allow_none=True,
    ) is None
    assert validate_float(
        None,
        field_name="optional_height",
        minimum=100,
        maximum=1,
        allow_none=True,
    ) is None
    with pytest.raises(ValueError, match="required_size"):
        validate_int(None, field_name="required_size", allow_none=False)


def test_validate_choice_accepts_all_values_and_rejects_invalid_inputs() -> None:
    choices_by_field = {
        "destination_position": {"top", "bottom"},
        "train_type_position": {"top", "bottom"},
        "metadata_order": {"destination_first", "train_type_first"},
        "hour_column_mode": {"separate", "center"},
        "striped_train_fill": {"none", "both", "metadata", "minute"},
        "destination_font_mode": {"independent", "train_type"},
        "train_type_font_mode": {"independent", "destination"},
        "minute_font_mode": {"independent", "destination", "train_type"},
        "minute_color_mode": {"legend", "custom"},
    }
    for field_name, choices in choices_by_field.items():
        for choice in choices:
            assert validate_choice(
                choice,
                field_name=field_name,
                choices=choices,
            ) == choice
        with pytest.raises(ValueError, match=field_name):
            validate_choice("invalid", field_name=field_name, choices=choices)
        with pytest.raises(ValueError, match=field_name):
            validate_choice(1, field_name=field_name, choices=choices)

    assert BORDER_STYLE_CHOICES == {
        "thin",
        "medium",
        "thick",
        "dashed",
        "dotted",
        "double",
    }
    assert DESTINATION_FONT_MODE_CHOICES == {"independent", "train_type"}
    assert TRAIN_TYPE_FONT_MODE_CHOICES == {"independent", "destination"}
    assert MINUTE_FONT_MODE_CHOICES == {
        "independent",
        "destination",
        "train_type",
    }
    assert METADATA_ORDER_CHOICES == {
        "destination_first",
        "train_type_first",
    }
    assert HOUR_COLUMN_MODE_CHOICES == {"separate", "center"}
    assert STRIPED_TRAIN_FILL_CHOICES == {
        "none",
        "both",
        "metadata",
        "minute",
    }
    assert MINUTE_COLOR_MODE_CHOICES == {"legend", "custom"}


def test_validate_border_completes_defaults_without_aliasing_input() -> None:
    value = {"top": {"color": "aabbcc"}}
    original = copy.deepcopy(value)

    result = validate_border(value, field_name="title_border")

    expected = asdict(BorderConfig())
    expected["top"]["color"] = "AABBCC"
    assert result == expected
    assert value == original
    assert result is not value
    assert result["top"] is not value["top"]
    assert result["top"] is not result["bottom"]

    result["top"]["enabled"] = True
    assert value == original


def test_validate_border_side_uses_defaults_and_normalizes_color() -> None:
    result = validate_border_side(
        {"color": "abcdef"},
        field_name="train_separator",
    )
    expected = asdict(BorderSideConfig())
    expected["color"] = "ABCDEF"
    assert result == expected


@pytest.mark.parametrize(
    ("value", "field_name"),
    [
        ([], "title_border"),
        ({"future_side": {}}, "title_border"),
        ({"top": {"future_key": True}}, "title_border.top"),
        ({"top": {"enabled": "true"}}, "title_border.top.enabled"),
        ({"top": {"color": "#AABBCC"}}, "title_border.top.color"),
        ({"top": {"style": "invalid"}}, "title_border.top.style"),
        ({"top": None}, "title_border.top"),
    ],
)
def test_validate_border_rejects_invalid_values_and_unknown_keys(
    value: object,
    field_name: str,
) -> None:
    with pytest.raises(ValueError, match=field_name.replace(".", r"\.")):
        validate_border(value, field_name="title_border")


def test_validate_version_accepts_only_exact_integer_two() -> None:
    assert validate_version({"version": 2}, expected=2) == 2

    for document in (
        {},
        {"version": True},
        {"version": 2.0},
        {"version": "2"},
        {"version": 1},
        {"version": 3},
    ):
        with pytest.raises(ValueError, match="version"):
            validate_version(document, expected=2)
