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
