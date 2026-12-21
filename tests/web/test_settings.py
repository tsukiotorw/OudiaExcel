import json

from src.web import settings


def test_none_values_are_saved_as_json_null_and_restored(
    tmp_path,
    monkeypatch,
) -> None:
    settings_path = tmp_path / "station_settings.json"
    monkeypatch.setattr(
        settings,
        "_get_settings_path",
        lambda: settings_path,
    )

    display_settings = {
        "title": {"fill": None},
        "header": {"fill": None},
        "train": {"minute_font_color": None},
    }
    settings.save_station_settings(
        "session",
        "file",
        {},
        {},
        display_settings=display_settings,
    )

    stored_text = settings_path.read_text(encoding="utf-8")
    stored_data = json.loads(stored_text)
    stored_settings = stored_data["sessions"]["session"]["file"]

    assert '"fill": null' in stored_text
    assert stored_settings["display_settings"] == display_settings
    assert settings.load_station_settings("session", "file") == stored_settings
