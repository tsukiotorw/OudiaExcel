import json

import pytest

from src.application import project_file as pf
from src.application.preset_settings import Preset
from src.models.train_type import TrainType
from src.timetable.display_config import TimetableDisplayConfig


def _document(**changes) -> str:
    return json.dumps({
        "version": 1,
        "oud2": {"file_name": "line.oud2", "relative_path": "line.oud2"},
        **changes,
    })


def test_save_and_load_round_trip(tmp_path) -> None:
    project = pf.Project(
        oud2_file_name="line.oud2",
        oud2_relative_path="data/line.oud2",
        stations=[pf.StationSetting("東京", "東", True, {"memo": 1})],
        config=TimetableDisplayConfig(title_font_name="Font"),
        base_preset_id="official-keio",
        design_extra={"future": "x"},
        train_types=[pf.TrainTypeSetting("普通", 1, {"fill": "ABCDEF"})],
        presets=[Preset("a", "昼", None, TimetableDisplayConfig())],
        extra={"note": "keep"},
    )
    path = tmp_path / "test.oudproj"

    pf.save_project(path, project)

    assert pf.load_project(path) == project


def test_load_project_uses_defaults_for_missing_items() -> None:
    project = pf.load_project_json(_document())

    assert project.config == TimetableDisplayConfig()
    assert project.stations == [] and project.presets == []


@pytest.mark.parametrize(
    "content",
    [
        "broken",
        _document(version=2),
        _document(oud2={"file_name": "a.oud2", "relative_path": "C:/a.oud2"}),
        _document(oud2={"file_name": "a.oud2", "relative_path": "/a.oud2"}),
        _document(stations=[{"name": "A"}, {"name": "A"}]),
        _document(train_types=[{"name": "A", "fill": "red"}]),
        _document(design={"base_preset_id": None, "config": {
            "title_font_size": 999,
        }}),
        _document(note="\ud800"),
        " " * (1024 * 1024 + 1),
    ],
    ids=[
        "broken", "version", "drive-path", "root-path",
        "duplicate-station", "color", "font-size", "surrogate", "too-large",
    ],
)
def test_load_project_rejects_invalid_file(content: str) -> None:

    with pytest.raises(ValueError):
        pf.load_project_json(content)


def test_train_type_settings_follow_names_after_reorder() -> None:
    before = [TrainType(0, "普通"), TrainType(1, "急行")]
    after = [TrainType(0, "急行"), TrainType(1, "普通")]
    config = TimetableDisplayConfig(
        train_type_colors={0: "#111111", 1: "222222"},
        train_type_visible={1: False},
    )
    missing = pf.TrainTypeSetting("特急", 1, {"fill": "333333"})

    saved = pf.update_train_type_settings([missing], config, before)
    restored = pf.apply_train_type_settings(
        TimetableDisplayConfig(), saved, after
    )

    assert restored.train_type_colors == {0: "222222", 1: "111111"}
    assert restored.train_type_visible == {0: False}
    assert missing in saved


def test_train_types_with_same_name_are_separated_by_order() -> None:
    types = [TrainType(0, "普通"), TrainType(1, "普通")]
    config = TimetableDisplayConfig(train_type_colors={1: "222222"})

    saved = pf.update_train_type_settings([], config, types)

    assert [(item.name, item.occurrence) for item in saved] == [("普通", 2)]


def test_oud2_reference_is_relative_and_found(tmp_path) -> None:
    oud2_path = tmp_path / "data" / "line.oud2"
    oud2_path.parent.mkdir()
    oud2_path.write_text("", encoding="utf-8")
    project_path = tmp_path / "test.oudproj"

    name, relative = pf.make_oud2_reference(project_path, oud2_path)

    assert (name, relative) == ("line.oud2", "data/line.oud2")
    project = pf.Project(name, relative)
    assert pf.find_oud2(project_path, project) == oud2_path.resolve()
    oud2_path.unlink()
    assert pf.find_oud2(project_path, project) is None
