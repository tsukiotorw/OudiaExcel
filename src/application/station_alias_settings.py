
"""駅略称と時刻表表示設定の保存・読み込み。"""

import ctypes
import json
import os
import re
import secrets
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

from src.timetable.display_config import (
    BorderConfig,
    BorderSideConfig,
    TimetableDisplayConfig,
    normalize_striped_train_fill,
)


def _get_settings_path() -> Path:
    """ユーザー設定ファイルの保存先を返す。"""
    if os.name == "nt":
        base_dir = Path(
            os.environ.get(
                "APPDATA",
                str(Path.home() / "AppData" / "Roaming"),
            )
        )
    else:
        base_dir = Path(
            os.environ.get(
                "XDG_CONFIG_HOME",
                str(Path.home() / ".config"),
            )
        )

    return base_dir / "OuDiaExcel" / "station_aliases.json"


def _load_settings_file() -> dict[str, Any]:
    """設定ファイル全体を読み込む。"""
    settings_path = _get_settings_path()

    if not settings_path.exists():
        return {"railways": {}}

    try:
        with settings_path.open("r", encoding="utf-8") as file:
            settings = json.load(file)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"設定ファイルを読み込めません: {settings_path}"
        ) from exc

    if not isinstance(settings, dict):
        raise ValueError("設定ファイルの形式が正しくありません。")

    railways = settings.get("railways", {})

    if not isinstance(railways, dict):
        raise ValueError("設定ファイルの形式が正しくありません。")

    return settings


def _get_railway_settings(
    settings: dict[str, Any],
    oud2_path: Path,
) -> dict[str, Any]:
    """指定路線の設定を取得し、旧形式にも対応する。"""
    railway_key = str(oud2_path.resolve())
    railway_settings = settings.get("railways", {}).get(
        railway_key,
        {},
    )

    if not isinstance(railway_settings, dict):
        raise ValueError("路線設定の形式が正しくありません。")

    # 旧形式では、駅名と略称が直接格納されていた。
    if "station_aliases" not in railway_settings:
        if all(
            isinstance(name, str) and isinstance(alias, str)
            for name, alias in railway_settings.items()
        ):
            return {
                "station_aliases": railway_settings,
                "display_config": {},
            }

        raise ValueError("路線設定の形式が正しくありません。")

    return railway_settings


_RECORD_VERSION = 1


def _get_config_path() -> Path:
    """保存先フォルダの場所を記録するファイルを返す。"""
    return _get_settings_path().with_name("config.json")


def _get_default_settings_dir() -> Path:
    """既定の保存先（ドキュメント内のOuDiaExcel）を返す。"""
    documents = Path.home() / "Documents"

    if os.name == "nt":
        # ドキュメントの場所を移動している場合にも対応する。
        buffer = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(
            None, 5, None, 0, buffer
        ) == 0:
            documents = Path(buffer.value)

    return documents / "OuDiaExcel"


def get_settings_dir() -> Path:
    """路線ごとの設定を保存するフォルダを返す。"""
    config_path = _get_config_path()

    if not config_path.exists():
        return _get_default_settings_dir()

    try:
        value = json.loads(config_path.read_text(encoding="utf-8"))
        settings_dir = value["settings_dir"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(
            f"保存先の記録を読み込めません: {config_path}"
        ) from exc

    if not isinstance(settings_dir, str) or not settings_dir:
        raise ValueError(f"保存先の記録が正しくありません: {config_path}")

    return Path(settings_dir)


def _same_path(first: str, second: str) -> bool:
    return os.path.normcase(first) == os.path.normcase(second)


def _read_record(path: Path) -> dict[str, Any]:
    """路線ごとの設定ファイルを読み込む。"""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"設定ファイルを読み込めません: {path}") from exc

    if (
        not isinstance(record, dict)
        or record.get("version") != _RECORD_VERSION
        or not isinstance(record.get("oud2_path"), str)
    ):
        raise ValueError(f"設定ファイルの形式が正しくありません: {path}")

    return record


def _candidate_paths(oud2_path: Path) -> list[Path]:
    """同じ.oud2名の設定ファイルを返す。"""
    settings_dir = get_settings_dir()

    if not settings_dir.is_dir():
        return []

    pattern = re.compile(
        re.escape(oud2_path.name) + r"( \(\d+\))?\.settings\.json",
        re.IGNORECASE,
    )
    return sorted(
        path for path in settings_dir.iterdir()
        if pattern.fullmatch(path.name)
    )


def _load_record(oud2_path: Path) -> tuple[Path | None, dict[str, Any]]:
    """路線の設定を返す。新形式がなければ旧形式から読む。"""
    target = str(oud2_path.resolve())
    error: ValueError | None = None

    for path in _candidate_paths(oud2_path):
        try:
            record = _read_record(path)
        except ValueError as exc:
            error = exc
            continue

        if _same_path(record["oud2_path"], target):
            return path, record

    # 壊れたファイルがあるときは、既定値で始めたように見せない。
    if error is not None:
        raise error

    settings = _load_settings_file()

    if target not in settings.get("railways", {}):
        return None, {}

    return None, _get_railway_settings(settings, oud2_path)


def _new_record_path(oud2_path: Path) -> Path:
    settings_dir = get_settings_dir()
    path = settings_dir / f"{oud2_path.name}.settings.json"
    number = 2

    while path.exists():
        path = settings_dir / f"{oud2_path.name} ({number}).settings.json"
        number += 1

    return path


def _write_record(path: Path, record: dict[str, Any]) -> None:
    """一時ファイルを経由して、安全に書き込む。"""
    temp_path = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temp_path.open("x", encoding="utf-8") as file:
            json.dump(record, file, ensure_ascii=False, indent=2)
            file.write("\n")
        temp_path.replace(path)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"設定ファイルを保存できません: {path}") from exc
    finally:
        temp_path.unlink(missing_ok=True)


def migrate_legacy_settings(oud2_path: Path) -> None:
    """旧形式の設定があり、新形式がなければコピーする。旧ファイルは残す。"""
    record_path, railway_settings = _load_record(oud2_path)

    if record_path is None and railway_settings:
        _save_railway_settings(
            oud2_path,
            _validate_aliases(railway_settings.get("station_aliases", {})),
        )


def find_moved_settings(oud2_path: Path) -> Path | None:
    """移動された可能性のある路線の設定ファイルを返す。

    現在の路線の設定がなく、同じファイル名で、記録先の.oud2が
    存在しないものを対象にする。複数ある場合は最も新しいもの。
    """
    record_path, railway_settings = _load_record(oud2_path)

    if record_path is not None or railway_settings:
        return None

    moved = [
        path for path in _candidate_paths(oud2_path)
        if not Path(_read_record(path)["oud2_path"]).exists()
    ]

    return max(moved, key=lambda path: path.stat().st_mtime, default=None)


def inherit_settings(oud2_path: Path, record_path: Path) -> None:
    """移動前の設定を、現在の.oud2の設定にする。"""
    record = _read_record(record_path)
    record["oud2_path"] = str(oud2_path.resolve())
    _write_record(record_path, record)


def change_settings_dir(new_dir: Path) -> None:
    """保存先を変更する。設定ファイルはコピーし、元のファイルは残す。

    変更先に同じ路線の記録がある場合は、変更先を優先する。
    途中で失敗した場合は、保存先を変更しない。
    """
    new_dir = Path(new_dir).resolve()

    try:
        old_dir = get_settings_dir()
    except ValueError:
        # 保存先の記録が壊れている場合も、選び直せるようにする。
        old_dir = None

    copied: list[Path] = []

    try:
        new_dir.mkdir(parents=True, exist_ok=True)

        if old_dir is not None and old_dir.is_dir():
            if old_dir.resolve() != new_dir:
                _copy_records(old_dir, new_dir, copied)

        config_path = _get_config_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = config_path.with_name(
            f".{config_path.name}.{secrets.token_hex(8)}.tmp"
        )
        try:
            temp_path.write_text(
                json.dumps(
                    {"settings_dir": str(new_dir)},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            temp_path.replace(config_path)
        finally:
            temp_path.unlink(missing_ok=True)

    except OSError as exc:
        for path in copied:
            path.unlink(missing_ok=True)
        raise ValueError(f"保存先を変更できません: {new_dir}") from exc


def _copy_records(old_dir: Path, new_dir: Path, copied: list[Path]) -> None:
    """設定ファイルをコピーする。作ったファイルはcopiedに記録する。"""
    pattern = re.compile(
        r"(.+\.oud2)( \(\d+\))?\.settings\.json", re.IGNORECASE
    )

    def recorded_path(path: Path) -> str | None:
        try:
            return os.path.normcase(_read_record(path)["oud2_path"])
        except ValueError:
            return None

    existing = {
        recorded_path(path)
        for path in new_dir.iterdir()
        if pattern.fullmatch(path.name)
    }

    for source in sorted(old_dir.iterdir()):
        match = pattern.fullmatch(source.name)

        if match is None or not source.is_file():
            continue

        key = recorded_path(source)

        if key is not None and key in existing:
            continue

        content = source.read_bytes()
        target = new_dir / source.name
        number = 2

        while target.exists() and target.read_bytes() != content:
            target = new_dir / f"{match[1]} ({number}).settings.json"
            number += 1

        if target.exists():
            continue

        with target.open("xb") as file:
            copied.append(target)
            file.write(content)


def _validate_station_no_mark(value: Any) -> dict[str, bool]:
    """駅ごとの無印設定を検証する。"""
    if not isinstance(value, dict):
        raise ValueError("駅の無印設定は辞書である必要があります。")

    if not all(
        isinstance(name, str) and isinstance(enabled, bool)
        for name, enabled in value.items()
    ):
        raise ValueError("駅の無印設定は駅名と真偽値の組み合わせである必要があります。")

    return value


def _validate_aliases(value: Any) -> dict[str, str]:
    """駅略称のデータ形式を検証する。"""
    if not isinstance(value, dict):
        raise ValueError("駅略称設定の形式が正しくありません。")

    if not all(
        isinstance(name, str) and isinstance(alias, str)
        for name, alias in value.items()
    ):
        raise ValueError("駅略称設定の形式が正しくありません。")

    return value


def load_station_no_mark(oud2_path: Path) -> dict[str, bool]:
    """駅ごとの無印設定を読み込む。"""
    railway_settings = _load_record(oud2_path)[1]

    value = railway_settings.get("station_no_mark", {})
    return _validate_station_no_mark(value)


def load_station_aliases(oud2_path: Path) -> dict[str, str]:
    """指定されたOuDiaSecondファイルの駅略称を読み込む。"""
    railway_settings = _load_record(oud2_path)[1]

    return _validate_aliases(
        railway_settings.get("station_aliases", {})
    ).copy()


def _border_config_from_dict(value: Any) -> BorderConfig:
    """辞書から罫線設定を復元する。"""
    if not isinstance(value, dict):
        raise ValueError("罫線設定の形式が正しくありません。")

    result = BorderConfig()

    for side in ("top", "bottom", "left", "right"):
        side_value = value.get(side)

        if side_value is None:
            continue

        if not isinstance(side_value, dict):
            raise ValueError("罫線設定の形式が正しくありません。")

        defaults = BorderSideConfig()
        allowed = {item.name for item in fields(BorderSideConfig)}
        values = {
            key: item
            for key, item in side_value.items()
            if key in allowed
        }

        try:
            side_config = BorderSideConfig(**values)
        except TypeError as exc:
            raise ValueError("罫線設定の形式が正しくありません。") from exc

        # JSONにない項目はデフォルト値を使う。
        for field in fields(BorderSideConfig):
            if field.name not in values:
                setattr(
                    side_config,
                    field.name,
                    getattr(defaults, field.name),
                )

        setattr(result, side, side_config)

    return result


def _display_config_from_dict(
    value: Any,
) -> TimetableDisplayConfig:
    """辞書から時刻表表示設定を復元する。"""
    if not isinstance(value, dict):
        raise ValueError("表示設定の形式が正しくありません。")

    config = TimetableDisplayConfig()

    # 設定ファイルに存在する、既知の項目だけを復元する。
    allowed_fields = {
        item.name for item in fields(TimetableDisplayConfig)
    }

    for name, item in value.items():
        if name not in allowed_fields:
            continue

        if name in {
            "title_border",
            "header_border",
            "hour_border",
            "train_border",
            "legend_border",
        }:
            setattr(config, name, _border_config_from_dict(item))
        elif name == "train_separator":
            if not isinstance(item, dict):
                raise ValueError("罫線設定の形式が正しくありません。")

            allowed = {
                field.name for field in fields(BorderSideConfig)
            }
            setattr(
                config,
                name,
                BorderSideConfig(
                    **{
                        key: val
                        for key, val in item.items()
                        if key in allowed
                    }
                ),
            )
        elif name in {
            "train_type_colors",
            "train_type_fills",
            "train_type_visible",
            "train_type_column_visible",
            "train_type_minute_highlight_enabled",
            "train_type_minute_highlight_fills",
        }:
            if not isinstance(item, dict):
                raise ValueError("列車種別設定の形式が正しくありません。")

            try:
                converted = {
                    int(key): val for key, val in item.items()
                }
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "列車種別設定の形式が正しくありません。"
                ) from exc

            setattr(config, name, converted)
        elif name == "striped_train_fill":
            setattr(
                config,
                name,
                normalize_striped_train_fill(item),
            )
        else:
            setattr(config, name, item)

    return config


def load_display_config(oud2_path: Path) -> TimetableDisplayConfig:
    """指定されたOuDiaSecondファイルの表示設定を読み込む。"""
    railway_settings = _load_record(oud2_path)[1]

    return _display_config_from_dict(
        railway_settings.get("display_config", {})
    )


def _save_railway_settings(
    oud2_path: Path,
    aliases: dict[str, str],
    display_config: TimetableDisplayConfig | None = None,
    station_no_mark: dict[str, bool] | None = None,
) -> None:
    """指定路線の設定を既存設定と合わせて、路線ごとのファイルに保存する。"""
    aliases = _validate_aliases(aliases)
    record_path, railway_settings = _load_record(oud2_path)

    # 指定されていない項目は、既存の値を維持する。
    current_config = railway_settings.get("display_config", {})

    if display_config is not None:
        current_config = asdict(display_config)

    if station_no_mark is None:
        station_no_mark = railway_settings.get("station_no_mark", {})

    _write_record(
        record_path or _new_record_path(oud2_path),
        {
            "version": _RECORD_VERSION,
            "oud2_path": str(oud2_path.resolve()),
            "station_aliases": aliases,
            "display_config": current_config,
            "station_no_mark": _validate_station_no_mark(station_no_mark),
        },
    )


def save_station_aliases(
    oud2_path: Path,
    aliases: dict[str, str],
) -> None:
    """指定されたOuDiaSecondファイルの駅略称を保存する。"""
    _save_railway_settings(oud2_path, aliases)


def save_station_settings(
    oud2_path: Path,
    aliases: dict[str, str],
    display_config: TimetableDisplayConfig,
    station_no_mark: dict[str, bool] | None = None,
) -> None:
    """駅略称・表示設定・無印設定を保存する。"""
    _save_railway_settings(
        oud2_path,
        aliases,
        display_config,
        station_no_mark,
    )
