"""プリセット設定の共通検証定義。"""

from __future__ import annotations

import math
import re
import types
import unicodedata
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, fields, is_dataclass
from types import MappingProxyType
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from src.timetable.display_config import (
    BorderConfig,
    BorderSideConfig,
    TimetableDisplayConfig,
)


FONT_SIZE_MIN = 6
FONT_SIZE_MAX = 72
TRAIN_COLUMN_WIDTH_MIN = 1
TRAIN_COLUMN_WIDTH_MAX = 50
TRAIN_ROW_HEIGHT_MIN = 1
TRAIN_ROW_HEIGHT_MAX = 100
LEGEND_ROW_HEIGHT_MIN = 10
LEGEND_ROW_HEIGHT_MAX = 100

BORDER_STYLE_CHOICES = frozenset(
    {"thin", "medium", "thick", "dashed", "dotted", "double"}
)
DESTINATION_POSITION_CHOICES = frozenset({"top", "bottom"})
TRAIN_TYPE_POSITION_CHOICES = frozenset({"top", "bottom"})
METADATA_ORDER_CHOICES = frozenset(
    {"destination_first", "train_type_first"}
)
HOUR_COLUMN_MODE_CHOICES = frozenset({"separate", "center"})
STRIPED_TRAIN_FILL_CHOICES = frozenset(
    {"none", "both", "metadata", "minute"}
)
DESTINATION_FONT_MODE_CHOICES = frozenset(
    {"independent", "train_type"}
)
TRAIN_TYPE_FONT_MODE_CHOICES = frozenset(
    {"independent", "destination"}
)
MINUTE_FONT_MODE_CHOICES = frozenset(
    {"independent", "destination", "train_type"}
)
MINUTE_COLOR_MODE_CHOICES = frozenset({"legend", "custom"})


@dataclass(frozen=True)
class FieldRule:
    kind: Literal[
        "color",
        "int",
        "float",
        "choice",
        "border",
        "border_side",
    ]
    allow_none: bool = False
    minimum: float | None = None
    maximum: float | None = None
    choices: frozenset[str] | None = None


_COLOR_FIELDS = (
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
)

_NULLABLE_COLOR_FIELDS = frozenset(
    {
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
)

_FONT_SIZE_FIELDS = (
    "title_font_size",
    "header_font_size",
    "hour_font_size",
    "metadata_font_size",
    "minute_font_size",
    "destination_font_size",
    "train_type_font_size",
    "legend_font_size",
    "legend_label_font_size",
)

_NULLABLE_FONT_SIZE_FIELDS = frozenset(
    {"destination_font_size", "train_type_font_size"}
)

_CHOICE_FIELDS = {
    "destination_position": DESTINATION_POSITION_CHOICES,
    "train_type_position": TRAIN_TYPE_POSITION_CHOICES,
    "metadata_order": METADATA_ORDER_CHOICES,
    "hour_column_mode": HOUR_COLUMN_MODE_CHOICES,
    "striped_train_fill": STRIPED_TRAIN_FILL_CHOICES,
    "destination_font_mode": DESTINATION_FONT_MODE_CHOICES,
    "train_type_font_mode": TRAIN_TYPE_FONT_MODE_CHOICES,
    "minute_font_mode": MINUTE_FONT_MODE_CHOICES,
    "minute_color_mode": MINUTE_COLOR_MODE_CHOICES,
}

_BORDER_FIELDS = (
    "title_border",
    "header_border",
    "hour_border",
    "train_border",
    "legend_border",
)

_CONFIG_FIELD_RULES: dict[str, FieldRule] = {
    **{
        name: FieldRule(
            kind="color",
            allow_none=name in _NULLABLE_COLOR_FIELDS,
        )
        for name in _COLOR_FIELDS
    },
    **{
        name: FieldRule(
            kind="int",
            allow_none=name in _NULLABLE_FONT_SIZE_FIELDS,
            minimum=FONT_SIZE_MIN,
            maximum=FONT_SIZE_MAX,
        )
        for name in _FONT_SIZE_FIELDS
    },
    "train_column_width": FieldRule(
        kind="float",
        minimum=TRAIN_COLUMN_WIDTH_MIN,
        maximum=TRAIN_COLUMN_WIDTH_MAX,
    ),
    "train_upper_row_height": FieldRule(
        kind="float",
        minimum=TRAIN_ROW_HEIGHT_MIN,
        maximum=TRAIN_ROW_HEIGHT_MAX,
    ),
    "train_lower_row_height": FieldRule(
        kind="float",
        minimum=TRAIN_ROW_HEIGHT_MIN,
        maximum=TRAIN_ROW_HEIGHT_MAX,
    ),
    "legend_row_height": FieldRule(
        kind="float",
        minimum=LEGEND_ROW_HEIGHT_MIN,
        maximum=LEGEND_ROW_HEIGHT_MAX,
    ),
    **{
        name: FieldRule(kind="choice", choices=choices)
        for name, choices in _CHOICE_FIELDS.items()
    },
    **{
        name: FieldRule(kind="border")
        for name in _BORDER_FIELDS
    },
    "train_separator": FieldRule(kind="border_side"),
}

CONFIG_FIELD_RULES: Mapping[str, FieldRule] = MappingProxyType(
    _CONFIG_FIELD_RULES
)

TYPE_ONLY_FIELDS = frozenset(
    {
        "up_header_text",
        "down_header_text",
        "title_font_name",
        "header_font_name",
        "hour_font_name",
        "metadata_font_name",
        "minute_font_name",
        "destination_font_name",
        "train_type_font_name",
        "legend_label_font_name",
        "legend_font_name",
        "use_train_type_short_name",
        "show_destination",
        "show_destination_legend",
        "show_legend",
        "show_train_type_legend",
        "show_up_destination_legend",
        "show_down_destination_legend",
        "timetable_border_width",
    }
)


def _invalid(field_name: str, reason: str) -> ValueError:
    return ValueError(f"{field_name}: {reason}")


def validate_color(
    value: object,
    *,
    field_name: str,
    allow_none: bool = False,
) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str):
        raise _invalid(field_name, "6桁の16進文字列が必要です")
    if re.fullmatch(r"[0-9A-Fa-f]{6}", value) is None:
        raise _invalid(field_name, "6桁の16進文字列が必要です")
    return value.upper()


def validate_int(
    value: object,
    *,
    field_name: str,
    minimum: int | None = None,
    maximum: int | None = None,
    allow_none: bool = False,
) -> int | None:
    if value is None and allow_none:
        return None
    if type(value) is not int:
        raise _invalid(field_name, "整数が必要です")
    if minimum is not None and value < minimum:
        raise _invalid(field_name, f"{minimum}以上である必要があります")
    if maximum is not None and value > maximum:
        raise _invalid(field_name, f"{maximum}以下である必要があります")
    return value


def validate_float(
    value: object,
    *,
    field_name: str,
    minimum: float | None = None,
    maximum: float | None = None,
    allow_none: bool = False,
) -> float | None:
    if value is None and allow_none:
        return None
    if type(value) not in (int, float):
        raise _invalid(field_name, "有限の数値が必要です")
    try:
        number = float(value)
    except OverflowError as exc:
        raise _invalid(field_name, "有限の数値が必要です") from exc
    if not math.isfinite(number):
        raise _invalid(field_name, "有限の数値が必要です")
    if minimum is not None and number < minimum:
        raise _invalid(field_name, f"{minimum}以上である必要があります")
    if maximum is not None and number > maximum:
        raise _invalid(field_name, f"{maximum}以下である必要があります")
    return number


def validate_choice(
    value: object,
    *,
    field_name: str,
    choices: Collection[str],
) -> str:
    if not isinstance(value, str):
        raise _invalid(field_name, "文字列の選択肢が必要です")
    if value not in choices:
        raise _invalid(field_name, "許可された値ではありません")
    return value


def validate_border_side(
    value: object,
    *,
    field_name: str,
) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise _invalid(field_name, "罫線の一辺は辞書である必要があります")

    defaults = asdict(BorderSideConfig())
    unknown_keys = [key for key in value if key not in defaults]
    if unknown_keys:
        raise _invalid(field_name, f"未知のキーがあります: {unknown_keys!r}")

    normalized = {**defaults, **value}
    enabled = normalized["enabled"]
    if type(enabled) is not bool:
        raise _invalid(f"{field_name}.enabled", "boolが必要です")

    color = validate_color(
        normalized["color"],
        field_name=f"{field_name}.color",
    )
    style = validate_choice(
        normalized["style"],
        field_name=f"{field_name}.style",
        choices=BORDER_STYLE_CHOICES,
    )
    return {
        "enabled": enabled,
        "color": color,
        "style": style,
    }


def validate_border(
    value: object,
    *,
    field_name: str,
) -> dict[str, dict[str, object]]:
    if not isinstance(value, Mapping):
        raise _invalid(field_name, "罫線は辞書である必要があります")

    defaults = BorderConfig()
    side_names = tuple(item.name for item in fields(BorderConfig))
    unknown_keys = [key for key in value if key not in side_names]
    if unknown_keys:
        raise _invalid(field_name, f"未知のキーがあります: {unknown_keys!r}")

    result: dict[str, dict[str, object]] = {}
    for side_name in side_names:
        side_value = value.get(side_name, asdict(getattr(defaults, side_name)))
        result[side_name] = validate_border_side(
            side_value,
            field_name=f"{field_name}.{side_name}",
        )
    return result


def validate_version(
    document: Mapping[str, object],
    *,
    expected: int,
) -> int:
    if not isinstance(document, Mapping):
        raise _invalid("version", "JSONオブジェクトが必要です")
    if "version" not in document:
        raise _invalid("version", "項目がありません")
    version = document["version"]
    if type(version) is not int:
        raise _invalid("version", "整数が必要です")
    if version != expected:
        raise _invalid("version", f"{expected}である必要があります")
    return version


def _matches_declared_type(value: object, expected_type: Any) -> bool:
    origin = get_origin(expected_type)

    if origin in (types.UnionType, Union):
        return any(
            _matches_declared_type(value, option)
            for option in get_args(expected_type)
        )

    if expected_type is Any:
        return True
    if expected_type is bool:
        return type(value) is bool
    if expected_type is int:
        return type(value) is int
    if expected_type is float:
        return type(value) in (int, float)
    if expected_type is str:
        return type(value) is str
    if origin is dict:
        if type(value) is not dict:
            return False
        key_type, item_type = get_args(expected_type)
        return all(
            _matches_declared_type(key, key_type)
            and _matches_declared_type(item, item_type)
            for key, item in value.items()
        )
    if isinstance(expected_type, type) and is_dataclass(expected_type):
        return isinstance(value, expected_type)
    if isinstance(expected_type, type):
        return isinstance(value, expected_type)
    return False


def has_unsafe_character(value: str) -> bool:
    """制御文字、サロゲート、XMLで使えない文字を含むかを返す。"""
    return any(
        unicodedata.category(char) in ("Cc", "Cs") or char in "\ufffe\uffff"
        for char in value
    )


def validate_config_field(
    field_name: str,
    value: object,
) -> object:
    if isinstance(value, str) and has_unsafe_character(value):
        raise _invalid(field_name, "使用できない文字が含まれています")

    rule = CONFIG_FIELD_RULES.get(field_name)
    if rule is not None:
        if rule.kind == "color":
            return validate_color(
                value,
                field_name=field_name,
                allow_none=rule.allow_none,
            )
        if rule.kind == "int":
            minimum = int(rule.minimum) if rule.minimum is not None else None
            maximum = int(rule.maximum) if rule.maximum is not None else None
            return validate_int(
                value,
                field_name=field_name,
                minimum=minimum,
                maximum=maximum,
                allow_none=rule.allow_none,
            )
        if rule.kind == "float":
            return validate_float(
                value,
                field_name=field_name,
                minimum=rule.minimum,
                maximum=rule.maximum,
                allow_none=rule.allow_none,
            )
        if rule.kind == "choice":
            if rule.choices is None:
                raise RuntimeError(f"{field_name}: 選択肢が定義されていません")
            return validate_choice(
                value,
                field_name=field_name,
                choices=rule.choices,
            )
        if rule.kind == "border":
            return validate_border(value, field_name=field_name)
        if rule.kind == "border_side":
            return validate_border_side(value, field_name=field_name)
        raise RuntimeError(f"{field_name}: 未対応の検証規則です")

    if field_name not in TYPE_ONLY_FIELDS:
        raise _invalid(field_name, "未定義の設定項目です")

    expected_type = get_type_hints(TimetableDisplayConfig)[field_name]
    if not _matches_declared_type(value, expected_type):
        raise _invalid(field_name, f"{expected_type!r}型が必要です")
    return value
