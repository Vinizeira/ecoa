from __future__ import annotations

from types import SimpleNamespace

from ecoa.infrastructure import ai_cleanup


def test_cleanup_page_selects_profile_and_saves_or_removes_templates(app, monkeypatch):
    from ecoa.ui.settings_sections import CleanupPage

    monkeypatch.setattr(ai_cleanup, "has_api_key", lambda: False)
    monkeypatch.setattr(ai_cleanup, "keyring_available", lambda: True)
    page = CleanupPage({"writing_profile": "concise"})
    assert page.profile.currentData() == "concise"
    page.template_name.setText("Email")
    page.template_content.setText("Use a greeting.\nKeep paragraphs concise.")
    page._save_template()
    assert page.values()["active_template"] == "Email"
    assert page.values()["personal_templates"] == [
        {"name": "Email", "content": "Use a greeting.\nKeep paragraphs concise."}
    ]
    page._remove_template()
    assert page.values()["active_template"] == ""
    assert page.values()["personal_templates"] == []


def test_persisted_profile_values_reach_the_settings_page(app):
    from ecoa.ui.app_window import PREF_KEYS, PremiumUI

    config = SimpleNamespace(
        audio=SimpleNamespace(device=None, auto_stop_silence_s=0),
        text=SimpleNamespace(writing_profile="professional",
                              personal_templates=[{"name": "Email", "content": "Use a greeting."}],
                              active_template="Email"),
        ui=SimpleNamespace(meeting_mode=False),
    )
    values = PremiumUI._engine_prefs(SimpleNamespace(app_cfg=config))
    assert values["writing_profile"] == "professional"
    assert values["personal_templates"] == config.text.personal_templates
    assert values["active_template"] == "Email"
    assert {"writing_profile", "personal_templates", "active_template"} <= set(PREF_KEYS)


def test_ai_cleanup_sends_selected_profile_and_template(monkeypatch):
    captured = {}

    class Messages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="Cleaned.")])

    client = SimpleNamespace(messages=Messages())
    cleaner = ai_cleanup.AICleaner()
    cleaner._client = client
    cleaner._client_key = "key"
    monkeypatch.setattr(ai_cleanup, "get_api_key", lambda: "key")
    monkeypatch.setitem(__import__("sys").modules, "anthropic", SimpleNamespace())

    assert cleaner.clean("raw text", "en", profile="professional", template="Format as email.") == "Cleaned."
    assert "professional register" in captured["system"]
    assert "Format as email." in captured["system"]
