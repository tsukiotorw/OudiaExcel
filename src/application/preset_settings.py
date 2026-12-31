"""OuDiaSecondファイルごとの表示設定プリセットを保存・読み込みする。"""

from __future__ import annotations

from copy import deepcopy
import json
import math
import os

import secrets
import stat
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from src.application.preset_validation import (
    has_unsafe_character,
    validate_config_field,
)
from src.application.station_alias_settings import (
    _display_config_from_dict,
)
from src.timetable.display_config import (
    TimetableDisplayConfig,
    normalize_striped_train_fill,
)



_FILE_VERSION = 2
_OFFICIAL_PRESETS_DIR = (
    Path(__file__).resolve().parents[1]
    / "timetable"
    / "presets"
    / "official"
)
_TRAIN_TYPE_CONFIG_FIELDS = {
    "train_type_colors",
    "train_type_fills",
    "train_type_visible",
    "train_type_column_visible",
    "train_type_minute_highlight_enabled",
    "train_type_minute_highlight_fills",
}
MAX_PRESET_JSON_BYTES = 1024 * 1024
_MAX_PRESET_JSON_DEPTH = 20


@dataclass
class Preset:
    """利用者作成の時刻表表示設定プリセット。"""

    id: str
    name: str
    base_preset_id: str | None
    config: TimetableDisplayConfig
    extra_config: dict[str, object] = field(default_factory=dict)


def _get_presets_path(oud2_path: Path) -> Path:
    """対象ファイルの隣にあるプリセットファイルのパスを返す。"""
    return oud2_path.with_name(f"{oud2_path.name}.presets.json")


def _invalid_data(path: str) -> ValueError:
    return ValueError(f"プリセットデータの形式が正しくありません: {path}")


def _has_surrogate(value: str) -> bool:
    return any("\ud800" <= char <= "\udfff" for char in value)


def _validate_extra_config_value(value: object, path: str) -> None:
    stack: list[tuple[object, int, bool]] = [(value, 0, False)]
    active_containers: set[int] = set()

    while stack:
        current, depth, exiting = stack.pop()
        if exiting:
            active_containers.remove(id(current))
            continue

        if type(current) is str:
            if _has_surrogate(current):
                raise _invalid_data(path)
            continue
        if current is None or type(current) in (bool, int):
            continue
        if type(current) is float:
            if not math.isfinite(current):
                raise _invalid_data(path)
            continue

        if type(current) is list:
            container_id = id(current)
            if container_id in active_containers:
                raise _invalid_data(path)
            if depth >= _MAX_PRESET_JSON_DEPTH:
                raise _invalid_data(path)

            active_containers.add(container_id)
            stack.append((current, depth, True))
            stack.extend(
                (item, depth + 1, False)
                for item in reversed(current)
            )
            continue

        if type(current) is dict:
            if any(
                type(key) is not str or _has_surrogate(key)
                for key in current
            ):
                raise _invalid_data(path)

            container_id = id(current)
            if container_id in active_containers:
                raise _invalid_data(path)
            if depth >= _MAX_PRESET_JSON_DEPTH:
                raise _invalid_data(path)

            active_containers.add(container_id)
            stack.append((current, depth, True))
            stack.extend(
                (item, depth + 1, False)
                for item in reversed(list(current.values()))
            )
            continue

        raise _invalid_data(path)


def _validated_display_config(value: Any) -> TimetableDisplayConfig:
    """既知の表示設定を検証し、既存の復元処理でオブジェクト化する。"""
    if type(value) is not dict:
        raise _invalid_data("config")

    config_field_names = {
        item.name for item in fields(TimetableDisplayConfig)
    }
    normalized = {
        name: item
        for name, item in value.items()
        if (
            name in config_field_names
            and name not in _TRAIN_TYPE_CONFIG_FIELDS
        )
    }

    # 旧形式のbool値を新形式の文字列に正規化する。
    if "striped_train_fill" in normalized:
        normalized["striped_train_fill"] = normalize_striped_train_fill(
            normalized["striped_train_fill"]
        )

    validated = {
        name: validate_config_field(name, item)
        for name, item in normalized.items()
    }
    return _display_config_from_dict(validated)


def _validated_preset(
    value: Any,
    seen_ids: set[str],
    seen_names: set[str],
) -> Preset:
    if type(value) is not dict or set(value) != {
        "id",
        "name",
        "base_preset_id",
        "config",
    }:
        raise _invalid_data("presets の項目")

    preset_id = value["id"]
    name = value["name"]
    base_preset_id = value["base_preset_id"]

    if not isinstance(preset_id, str) or not preset_id.strip():
        raise _invalid_data("preset.id")
    if preset_id in seen_ids:
        raise ValueError(f"プリセットIDが重複しています: {preset_id}")
    if not isinstance(name, str) or not name.strip():
        raise _invalid_data("preset.name")

    normalized_name = name.strip()
    if normalized_name in seen_names:
        raise ValueError(f"プリセット名が重複しています: {name}")

    if base_preset_id is not None and (
        not isinstance(base_preset_id, str) or not base_preset_id.strip()
    ):
        raise _invalid_data("preset.base_preset_id")
    if not isinstance(value["config"], dict):
        raise _invalid_data("preset.config")
    for field_name, text in (
        ("preset.id", preset_id),
        ("preset.name", name),
        ("preset.base_preset_id", base_preset_id),
    ):
        if text is not None and has_unsafe_character(text):
            raise _invalid_data(field_name)

    config_field_names = {
        item.name for item in fields(TimetableDisplayConfig)
    }
    config_data = value["config"]
    known_config = {
        name: item
        for name, item in config_data.items()
        if name in config_field_names
    }
    extra_config = {
        name: item
        for name, item in config_data.items()
        if name not in config_field_names
    }
    for extra_name, extra_value in extra_config.items():
        if _has_surrogate(extra_name):
            raise _invalid_data("preset.config のキー")
        _validate_extra_config_value(extra_value, f"config.{extra_name}")

    config = _validated_display_config(known_config)
    seen_ids.add(preset_id)
    seen_names.add(normalized_name)

    return Preset(
        id=preset_id,
        name=name,
        base_preset_id=base_preset_id,
        config=config,
        extra_config=extra_config,
    )


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"JSON定数は使用できません: {value}")


def _read_document(path: Path) -> Any:
    try:
        if path.stat().st_size > MAX_PRESET_JSON_BYTES:
            raise ValueError("プリセットJSONは1MiB以下にしてください")
        with path.open("r", encoding="utf-8") as file:
            return json.load(file, parse_constant=_reject_json_constant)
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise ValueError(
            f"プリセットファイルを読み込めません: {path}"
        ) from exc


def _check_json_depth(value: object) -> None:
    stack = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > _MAX_PRESET_JSON_DEPTH:
            raise _invalid_data("JSONのネストが深すぎます")
        if type(current) is dict:
            stack.extend((item, depth + 1) for item in current.values())
        elif type(current) is list:
            stack.extend((item, depth + 1) for item in current)


def load_presets_json(data: str | bytes) -> list[Preset]:
    """JSON文字列またはバイト列からv2プリセットを検証して読み込む。"""
    if isinstance(data, bytes):
        if len(data) > MAX_PRESET_JSON_BYTES:
            raise ValueError("プリセットJSONは1MiB以下にしてください")
        try:
            data = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _invalid_data("JSON文字コード") from exc
    elif not isinstance(data, str):
        raise _invalid_data("JSON")
    try:
        encoded_data = data.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise _invalid_data("JSON文字コード") from exc

    if len(encoded_data) > MAX_PRESET_JSON_BYTES:
        raise ValueError("プリセットJSONは1MiB以下にしてください")
    try:
        document = json.loads(data, parse_constant=_reject_json_constant)
        _check_json_depth(document)
        return _validated_document(document)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise _invalid_data("JSON") from exc


def _validated_document(document: Any) -> list[Preset]:
    if type(document) is not dict or set(document) != {"version", "presets"}:
        raise _invalid_data("ファイル")
    if type(document["version"]) is not int or document["version"] != _FILE_VERSION:
        raise ValueError("未対応のプリセットファイルバージョンです")
    entries = document["presets"]
    if type(entries) is not list:
        raise _invalid_data("presets")
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    return [_validated_preset(entry, seen_ids, seen_names) for entry in entries]


def presets_to_json(presets: list[Preset]) -> str:
    """v2プリセットをUTF-8 JSON文字列にシリアライズする。"""
    document = {
        "version": _FILE_VERSION,
        "presets": _serialize_presets(presets),
    }

    _check_json_depth(document)

    result = json.dumps(
        document,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )
    if len(result.encode("utf-8")) > MAX_PRESET_JSON_BYTES:
        raise ValueError("プリセットJSONは1MiB以下にしてください")
    return result + "\n"


def _load_presets_file(path: Path) -> list[Preset]:
    if not path.exists():
        return []

    document = _read_document(path)
    _check_json_depth(document)
    return _validated_document(document)


def load_presets(oud2_path: Path) -> list[Preset]:
    """指定されたOuDiaSecondファイルの利用者プリセットを読み込む。"""
    path = _get_presets_path(oud2_path)

    try:
        return _load_presets_file(path)
    except ValueError as exc:
        # エラーメッセージにファイルパスが含まれていなければ追加する。
        if str(path) in str(exc):
            raise

        raise ValueError(
            f"{exc} (ファイル: {path})"
        ) from exc


def load_official_presets() -> list[Preset]:
    """アプリに同梱された公式プリセットを読み込む。"""
    presets: list[Preset] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()

    for path in sorted(
        _OFFICIAL_PRESETS_DIR.glob("*.json"),
        key=lambda item: item.name,
    ):
        try:
            file_presets = _load_presets_file(path)
        except ValueError as exc:
            if str(path) in str(exc):
                raise
            raise ValueError(
                f"{exc} (ファイル: {path})"
            ) from exc

        for preset in file_presets:
            if preset.id in seen_ids:
                raise ValueError(
                    f"プリセットIDが重複しています: "
                    f"{preset.id} (ファイル: {path})"
                )

            normalized_name = preset.name.strip()
            if normalized_name in seen_names:
                raise ValueError(
                    f"プリセット名が重複しています: "
                    f"{preset.name} (ファイル: {path})"
                )

            seen_ids.add(preset.id)
            seen_names.add(normalized_name)
            presets.append(preset)

    return presets


def apply_preset(
    current_config: TimetableDisplayConfig,
    preset: Preset,
) -> TimetableDisplayConfig:
    """プリセットを適用し、列車種別ごとの設定は維持する。"""
    if not isinstance(current_config, TimetableDisplayConfig):
        raise _invalid_data("current_config")

    if not isinstance(preset, Preset):
        raise _invalid_data("preset")

    if not isinstance(preset.config, TimetableDisplayConfig):
        raise _invalid_data("preset.config")

    # 現在の設定を基準にする。
    merged_config = asdict(current_config)
    preset_config = asdict(preset.config)

    # 列車種別インデックスに依存し、別のダイヤでは意味がずれる6項目を保持し、それ以外をプリセットの値で更新する。
    for name, value in preset_config.items():
        if name not in _TRAIN_TYPE_CONFIG_FIELDS:
            merged_config[name] = value

    return _display_config_from_dict(merged_config)


def load_presets_file(path: Path) -> list[Preset]:
    """利用者が選んだJSONファイルからプリセットを読み込む。"""
    if not path.is_file():
        raise ValueError(f"プリセットファイルがありません: {path}")

    try:
        return _load_presets_file(path)
    except ValueError as exc:
        if str(path) in str(exc):
            raise
        raise ValueError(f"{exc} (ファイル: {path})") from exc


def merge_presets(
    current: list[Preset],
    imported: list[Preset],
) -> list[Preset]:
    """読み込んだプリセットを追加する。重複するIDと名前は変更する。"""
    result = list(current)
    ids = {preset.id for preset in result}
    names = {preset.name.strip() for preset in result}

    for preset in imported:
        preset_id = preset.id
        while preset_id in ids:
            preset_id = secrets.token_hex(8)

        name = preset.name
        number = 2
        while name.strip() in names:
            name = f"{preset.name.strip()} ({number})"
            number += 1

        ids.add(preset_id)
        names.add(name.strip())
        result.append(replace(preset, id=preset_id, name=name))

    return result


def overwrite_preset(
    presets: list[Preset],
    preset_id: str,
    config: TimetableDisplayConfig,
) -> list[Preset]:
    """指定IDの設定だけを置き換える。名前や未知項目は保持する。"""
    if not any(preset.id == preset_id for preset in presets):
        raise ValueError("上書きするプリセットが見つかりません")

    return [
        replace(preset, config=deepcopy(config))
        if preset.id == preset_id
        else preset
        for preset in presets
    ]


def rename_preset(
    presets: list[Preset],
    preset_id: str,
    new_name: str,
) -> list[Preset]:
    """指定IDのプリセットの名前を変更する。"""
    name = new_name.strip()

    if not name:
        raise ValueError("プリセット名を入力してください")
    if not any(preset.id == preset_id for preset in presets):
        raise ValueError("名前を変更するプリセットが見つかりません")
    if any(
        preset.id != preset_id and preset.name.strip() == name
        for preset in presets
    ):
        raise ValueError("同じ名前のプリセットがあります")

    return [
        replace(preset, name=name) if preset.id == preset_id else preset
        for preset in presets
    ]


def delete_preset(presets: list[Preset], preset_id: str) -> list[Preset]:
    """指定IDのプリセットを取り除く。"""
    remaining = [preset for preset in presets if preset.id != preset_id]

    if len(remaining) == len(presets):
        raise ValueError("削除するプリセットが見つかりません")

    return remaining


def apply_official_preset(
    current_config: TimetableDisplayConfig,
    preset: Preset,
) -> TimetableDisplayConfig:
    """互換性のため公式プリセット適用関数を維持する。"""
    return apply_preset(current_config, preset)


def _serialize_presets(presets: list[Preset]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    config_field_names = {
        item.name for item in fields(TimetableDisplayConfig)
    }

    for preset in presets:
        if not isinstance(preset, Preset):
            raise _invalid_data("presets の項目")
        if not isinstance(preset.config, TimetableDisplayConfig):
            raise _invalid_data("preset.config")
        if type(preset.extra_config) is not dict:
            raise _invalid_data("preset.extra_config")
        if any(not isinstance(name, str) for name in preset.extra_config):
            raise _invalid_data("preset.extra_config のキー")
        for name, value in preset.extra_config.items():
            _validate_extra_config_value(
                value,
                f"preset.extra_config.{name}",
            )

        config_data = asdict(preset.config)
        for name in _TRAIN_TYPE_CONFIG_FIELDS:
            config_data.pop(name)

        entry = {
            "id": preset.id,
            "name": preset.name,
            "base_preset_id": preset.base_preset_id,
            "config": {
                **config_data,
                **{
                    name: value
                    for name, value in preset.extra_config.items()
                    if name not in config_field_names
                },
            },
        }

        # 読み込み時と同じ条件で検証する。
        validated = _validated_preset(
            entry,
            seen_ids,
            seen_names,
        )

        serialized_config = asdict(validated.config)
        for name in _TRAIN_TYPE_CONFIG_FIELDS:
            serialized_config.pop(name)
        serialized_config.update(validated.extra_config)

        result.append(
            {
                "id": validated.id,
                "name": validated.name,
                "base_preset_id": validated.base_preset_id,
                "config": serialized_config,
            }
        )

    return result


def save_presets(oud2_path: Path, presets: list[Preset]) -> None:
    """利用者プリセットを安全に保存する。"""
    if type(presets) is not list:
        raise _invalid_data("presets")

    serialized = _serialize_presets(presets)
    path = _get_presets_path(oud2_path)

    # 保存すると読み込めなくなる大きさは、書き込む前に拒否する。
    content = json.dumps(
        {"version": _FILE_VERSION, "presets": serialized},
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    ) + "\n"
    if len(content.replace("\n", os.linesep).encode("utf-8")) > (
        MAX_PRESET_JSON_BYTES
    ):
        raise ValueError("プリセットの合計が1MiBを超えるため保存できません")

    # 不正・未知バージョンの既存ファイルを黙って置き換えない。
    _load_presets_file(path)

    temp_path: Path | None = None
    temp_fd: int | None = None

    try:
        path.parent.mkdir(parents=True, exist_ok=True)

        # 既存ファイルがあれば、そのアクセス権限を引き継ぐ。
        existing_mode = (
            stat.S_IMODE(path.stat().st_mode)
            if path.exists()
            else None
        )

        # 通常のファイル作成と同じく、umaskを考慮した権限で作成する。
        for _ in range(100):
            candidate = path.with_name(
                f".{path.name}.{secrets.token_hex(8)}.tmp"
            )
            try:
                temp_fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o666,
                )
                temp_path = candidate
                break
            except FileExistsError:
                continue
        else:
            raise FileExistsError("一時ファイルを作成できません")

        with os.fdopen(temp_fd, "w", encoding="utf-8") as file:
            temp_fd = None

            if existing_mode is not None:
                os.chmod(temp_path, existing_mode)

            json.dump(
                {"version": _FILE_VERSION, "presets": serialized},
                file,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )
            file.write("\n")

        temp_path.replace(path)

    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(
            f"プリセットファイルを保存できません: {path}"
        ) from exc

    finally:
        if temp_fd is not None:
            os.close(temp_fd)

        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
