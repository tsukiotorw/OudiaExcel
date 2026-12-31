"""プロジェクトファイル（.oudproj）v1の読み書き。

仕様は docs/design/oudproj仕様.md を参照する。
"""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
from typing import Any

from src.application.preset_settings import (
    MAX_PRESET_JSON_BYTES,
    Preset,
    load_presets_json,
    presets_to_json,
)
from src.application.preset_validation import has_unsafe_character
from src.models.train_type import TrainType
from src.timetable.display_config import TimetableDisplayConfig


PROJECT_VERSION = 1
MAX_PROJECT_BYTES = MAX_PRESET_JSON_BYTES
_MAX_DEPTH = 20

# ファイル内のキー → TimetableDisplayConfigの列車種別ごとの辞書
_TRAIN_TYPE_FIELDS = {
    "text_color": "train_type_colors",
    "fill": "train_type_fills",
    "legend_visible": "train_type_visible",
    "column_visible": "train_type_column_visible",
    "minute_highlight_enabled": "train_type_minute_highlight_enabled",
    "minute_highlight_fill": "train_type_minute_highlight_fills",
}
_COLOR_KEYS = {"text_color", "fill", "minute_highlight_fill"}
_TOP_KEYS = {
    "version", "oud2", "stations", "design", "train_types", "presets",
}


@dataclass
class StationSetting:
    name: str
    alias: str = ""
    no_mark: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class TrainTypeSetting:
    name: str
    occurrence: int = 1
    values: dict[str, str | bool] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class Project:
    oud2_file_name: str
    oud2_relative_path: str | None = None
    stations: list[StationSetting] = field(default_factory=list)
    config: TimetableDisplayConfig = field(
        default_factory=TimetableDisplayConfig
    )
    base_preset_id: str | None = None
    design_extra: dict[str, Any] = field(default_factory=dict)
    train_types: list[TrainTypeSetting] = field(default_factory=list)
    presets: list[Preset] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


def _invalid(name: str) -> ValueError:
    return ValueError(f"プロジェクトファイルの項目が正しくありません: {name}")


# ---- 列車種別の対応付け ------------------------------------------------

def _type_keys(train_types: Sequence[TrainType]) -> list[tuple[str, int, int]]:
    """(種別名, 同名内の順番, index) の一覧を返す。"""
    counts: dict[str, int] = {}
    result = []

    for train_type in sorted(train_types, key=lambda item: item.index):
        counts[train_type.name] = counts.get(train_type.name, 0) + 1
        result.append(
            (train_type.name, counts[train_type.name], train_type.index)
        )

    return result


def update_train_type_settings(
    current: Sequence[TrainTypeSetting],
    config: TimetableDisplayConfig,
    train_types: Sequence[TrainType],
) -> list[TrainTypeSetting]:
    """configの内容を反映する。今の.oud2にない種別の設定は残す。"""
    remaining = {(item.name, item.occurrence): item for item in current}
    result = []

    for name, occurrence, index in _type_keys(train_types):
        previous = remaining.pop((name, occurrence), None)
        values: dict[str, str | bool] = {}

        for key, config_field in _TRAIN_TYPE_FIELDS.items():
            value = getattr(config, config_field).get(index)
            if value is None or value == "":
                continue
            if key in _COLOR_KEYS:
                value = value.removeprefix("#").upper()
            values[key] = value

        extra = previous.extra if previous else {}
        if values or extra:
            result.append(TrainTypeSetting(name, occurrence, values, extra))

    return result + list(remaining.values())


def apply_train_type_settings(
    config: TimetableDisplayConfig,
    settings: Sequence[TrainTypeSetting],
    train_types: Sequence[TrainType],
) -> TimetableDisplayConfig:
    """種別名の対応で、列車種別ごとの設定を組み立てる。"""
    by_key = {(item.name, item.occurrence): item for item in settings}
    dictionaries: dict[str, dict] = {
        name: {} for name in _TRAIN_TYPE_FIELDS.values()
    }

    for name, occurrence, index in _type_keys(train_types):
        item = by_key.get((name, occurrence))
        if item is None:
            continue
        for key, value in item.values.items():
            dictionaries[_TRAIN_TYPE_FIELDS[key]][index] = value

    return replace(deepcopy(config), **dictionaries)


# ---- .oud2の参照 -------------------------------------------------------

def make_oud2_reference(
    project_path: Path,
    oud2_path: Path,
) -> tuple[str, str | None]:
    """(ファイル名, プロジェクトからの相対パス) を返す。"""
    try:
        relative = os.path.relpath(
            oud2_path.resolve(), project_path.resolve().parent
        )
    except ValueError:  # Windowsの別ドライブ
        return oud2_path.name, None

    return oud2_path.name, Path(relative).as_posix()


def find_oud2(project_path: Path, project: Project) -> Path | None:
    """相対パス、同じフォルダの順に.oud2を探す。"""
    folder = project_path.parent

    for value in (project.oud2_relative_path, project.oud2_file_name):
        if value and (folder / value).is_file():
            return (folder / value).resolve()

    return None


# ---- 読み込み ----------------------------------------------------------

def _check_depth(value: object) -> None:
    stack = [(value, 1)]

    while stack:
        current, depth = stack.pop()
        if depth > _MAX_DEPTH:
            raise ValueError("JSONのネストが深すぎます")
        if isinstance(current, dict):
            stack.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            stack.extend((item, depth + 1) for item in current)


def _reject_constant(value: str) -> None:
    raise ValueError(f"JSON定数は使用できません: {value}")


def _text(value: object, name: str, *, empty: bool = False) -> str:
    if (
        not isinstance(value, str)
        or (not empty and not value)
        or has_unsafe_character(value)
    ):
        raise _invalid(name)
    return value


def _object_list(value: object, name: str) -> list[dict]:
    if not isinstance(value, list) or not all(
        isinstance(item, dict) for item in value
    ):
        raise _invalid(name)
    return value


def _load_oud2_reference(value: object) -> tuple[str, str | None]:
    if not isinstance(value, dict) or set(value) != {
        "file_name", "relative_path",
    }:
        raise _invalid("oud2")

    file_name = _text(value["file_name"], "oud2.file_name")
    if PureWindowsPath(file_name).name != file_name:
        raise _invalid("oud2.file_name")

    relative = value["relative_path"]
    if relative is not None:
        relative = _text(relative, "oud2.relative_path")
        # 絶対パスは受け付けない。
        if (
            PurePosixPath(relative).is_absolute()
            or PureWindowsPath(relative).anchor
        ):
            raise _invalid("oud2.relative_path")

    return file_name, relative


def _load_stations(value: object) -> list[StationSetting]:
    result = []
    names: set[str] = set()

    for item in _object_list(value, "stations"):
        name = _text(item.get("name"), "stations.name")
        alias = _text(item.get("alias", ""), "stations.alias", empty=True)
        no_mark = item.get("no_mark", False)
        if name in names or type(no_mark) is not bool:
            raise _invalid("stations")
        names.add(name)
        extra = {
            key: val for key, val in item.items()
            if key not in ("name", "alias", "no_mark")
        }
        result.append(StationSetting(name, alias, no_mark, extra))

    return result


def _load_train_types(value: object) -> list[TrainTypeSetting]:
    result = []
    keys: set[tuple[str, int]] = set()

    for item in _object_list(value, "train_types"):
        name = _text(item.get("name"), "train_types.name", empty=True)
        occurrence = item.get("occurrence", 1)
        if type(occurrence) is not int or occurrence < 1:
            raise _invalid("train_types.occurrence")
        if (name, occurrence) in keys:
            raise _invalid("train_types")
        keys.add((name, occurrence))

        values: dict[str, str | bool] = {}
        extra = {}
        for key, val in item.items():
            if key in ("name", "occurrence"):
                continue
            if key not in _TRAIN_TYPE_FIELDS:
                extra[key] = val
            elif key in _COLOR_KEYS:
                if not isinstance(val, str) or not re.fullmatch(
                    "[0-9A-Fa-f]{6}", val
                ):
                    raise _invalid(f"train_types.{key}")
                values[key] = val.upper()
            elif type(val) is bool:
                values[key] = val
            else:
                raise _invalid(f"train_types.{key}")
        result.append(TrainTypeSetting(name, occurrence, values, extra))

    return result


def load_project_json(data: bytes | str) -> Project:
    """JSONのバイト列または文字列からプロジェクトを読み込む。"""
    encoded = data.encode("utf-8") if isinstance(data, str) else data
    if len(encoded) > MAX_PROJECT_BYTES:
        raise ValueError("プロジェクトファイルが大きすぎます（上限1MiB）")

    try:
        document = json.loads(
            encoded.decode("utf-8-sig"),
            parse_constant=_reject_constant,
        )
        _check_depth(document)
        # 書き戻せない文字（サロゲート）を含むファイルは拒否する。
        json.dumps(document, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
    except (ValueError, RecursionError) as exc:
        raise ValueError("プロジェクトファイルを読み込めません") from exc

    if not isinstance(document, dict):
        raise _invalid("全体")
    version = document.get("version")
    if type(version) is not int or version != PROJECT_VERSION:
        raise ValueError("対応していないプロジェクトのバージョンです")

    file_name, relative_path = _load_oud2_reference(document.get("oud2"))
    design = document.get("design", {"base_preset_id": None, "config": {}})
    if not isinstance(design, dict) or set(design) != {
        "base_preset_id", "config",
    }:
        raise _invalid("design")

    # デザインとプリセットは、プリセットと同じ検証を使う。
    (design_preset,) = load_presets_json(json.dumps({
        "version": 2,
        "presets": [{"id": "design", "name": "design", **design}],
    }))
    presets = load_presets_json(json.dumps({
        "version": 2,
        "presets": document.get("presets", []),
    }))

    return Project(
        oud2_file_name=file_name,
        oud2_relative_path=relative_path,
        stations=_load_stations(document.get("stations", [])),
        config=design_preset.config,
        base_preset_id=design_preset.base_preset_id,
        design_extra=design_preset.extra_config,
        train_types=_load_train_types(document.get("train_types", [])),
        presets=presets,
        extra={
            key: value for key, value in document.items()
            if key not in _TOP_KEYS
        },
    )


def load_project(path: Path) -> Project:
    try:
        with path.open("rb") as file:
            data = file.read(MAX_PROJECT_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"プロジェクトを開けません: {path}") from exc

    return load_project_json(data)


# ---- 書き出し ----------------------------------------------------------

def project_to_json(project: Project) -> str:
    """プロジェクトをJSON文字列にする。読み込めない内容は拒否する。"""
    design_preset = Preset(
        id="design",
        name="design",
        base_preset_id=project.base_preset_id,
        config=project.config,
        extra_config=project.design_extra,
    )
    design = json.loads(presets_to_json([design_preset]))["presets"][0]

    document = {
        "version": PROJECT_VERSION,
        "oud2": {
            "file_name": project.oud2_file_name,
            "relative_path": project.oud2_relative_path,
        },
        "stations": [
            {
                **item.extra,
                "name": item.name,
                "alias": item.alias,
                "no_mark": item.no_mark,
            }
            for item in project.stations
        ],
        "design": {
            "base_preset_id": design["base_preset_id"],
            "config": design["config"],
        },
        "train_types": [
            {
                **item.extra,
                "name": item.name,
                "occurrence": item.occurrence,
                **item.values,
            }
            for item in project.train_types
        ],
        "presets": json.loads(presets_to_json(project.presets))["presets"],
        **project.extra,
    }
    content = json.dumps(
        document, ensure_ascii=False, indent=2, allow_nan=False
    ) + "\n"
    load_project_json(content)
    return content


def save_project(path: Path, project: Project) -> None:
    """一時ファイルを経由して保存する。"""
    content = project_to_json(project)
    temp_path = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")

    try:
        with temp_path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(content)
        temp_path.replace(path)
    except OSError as exc:
        raise ValueError(f"プロジェクトを保存できません: {path}") from exc
    finally:
        temp_path.unlink(missing_ok=True)
