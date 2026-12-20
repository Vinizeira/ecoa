from __future__ import annotations

import json

from ecoa.infrastructure.configuration import ConfigStore


def test_config_store_persists_settings_and_resolves_database_path(tmp_path) -> None:
    store = ConfigStore(tmp_path)
    config = store.load()
    config.model.language = "pt"
    store.save(config)

    loaded = store.load()

    assert loaded.model.language == "pt"
    assert loaded.history_db == tmp_path / "history.sqlite3"
    assert "history_db" not in json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))


def test_meeting_mode_setting_is_persisted_off_by_default(tmp_path) -> None:
    store = ConfigStore(tmp_path)
    config = store.load()

    assert config.ui.meeting_mode is False
    config.ui.meeting_mode = True
    store.save(config)

    loaded = store.load()
    assert loaded.ui.meeting_mode is True


def test_writing_profile_and_personal_templates_persist_locally(tmp_path) -> None:
    store = ConfigStore(tmp_path)
    config = store.load()
    config.text.writing_profile = "professional"
    config.text.personal_templates = [{"name": "Email", "content": "Use a clear subject and greeting."}]
    config.text.active_template = "Email"
    store.save(config)

    loaded = store.load()
    assert loaded.text.writing_profile == "professional"
    assert loaded.text.personal_templates == config.text.personal_templates
    assert loaded.text.active_template == "Email"


def test_new_writing_settings_default_to_existing_cleanup_behavior() -> None:
    from ecoa.application.settings import TextConfig

    config = TextConfig()
    assert config.writing_profile == "standard"
    assert config.personal_templates == []
    assert config.active_template == ""


def test_environment_values_override_json_and_legacy_names_are_fallbacks(
    tmp_path, monkeypatch
) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"model": {"language": "fr"}, "text": {"remove_fillers": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ECOA_LANGUAGE", "pt")
    monkeypatch.setenv("WF_LANGUAGE", "es")
    monkeypatch.setenv("WF_REMOVE_FILLERS", "off")

    config = ConfigStore(tmp_path).load()

    assert config.model.language == "pt"
    assert config.text.remove_fillers is False


def test_old_audio_defaults_move_to_continuation_window_but_custom_values_stay(tmp_path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"audio": {"silence_to_end_ms": 700, "partial_interval_s": 2.0}}),
        encoding="utf-8",
    )

    config = ConfigStore(tmp_path).load()

    assert config.audio.silence_to_end_ms == 1_200
    assert config.audio.partial_interval_s == 2.0


def test_previous_live_preview_default_migrates_to_faster_interval(tmp_path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"audio": {"partial_interval_s": 0.4}}),
        encoding="utf-8",
    )

    config = ConfigStore(tmp_path).load()

    assert config.audio.partial_interval_s == 0.25


def test_saved_500ms_endpoint_migrates_to_continuation_window(tmp_path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"audio": {"silence_to_end_ms": 500}}),
        encoding="utf-8",
    )

    config = ConfigStore(tmp_path).load()

    assert config.audio.silence_to_end_ms == 1_200


def test_custom_silence_endpoint_is_preserved(tmp_path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"audio": {"silence_to_end_ms": 1_200}}),
        encoding="utf-8",
    )

    config = ConfigStore(tmp_path).load()

    assert config.audio.silence_to_end_ms == 1_200


def test_saved_beam_5_migrates_to_device_aware_default(tmp_path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"model": {"final_beam_size": 5}}),
        encoding="utf-8",
    )

    assert ConfigStore(tmp_path).load().model.final_beam_size == 0


def test_read_aloud_default_moves_off_a_combo_already_in_use(tmp_path) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"hotkeys": {"toggle_listen": "<ctrl>+<alt>+r"}}),
        encoding="utf-8",
    )

    hk = ConfigStore(tmp_path).load().hotkeys
    assert hk.toggle_listen == "<ctrl>+<alt>+r" and hk.read_aloud == "<ctrl>+<alt>+t"
