from ecoa.application.meeting import export_markdown, export_srt, export_text


def test_srt_export_times_cues_from_first_entry_without_overlap():
    result = export_srt([(100.0, "Ana: Bom dia."), (101.0, " "), (102.0, "Bruno: " + "x" * 200)])
    assert result == (
        "1\n00:00:00,000 --> 00:00:01,500\nAna: Bom dia.\n\n"
        "2\n00:00:02,000 --> 00:00:09,000\nBruno: " + "x" * 200 + "\n"
    )
    # A cue never runs past the next one.
    assert "00:00:00,000 --> 00:00:01,000" in export_srt([(0.0, "y" * 60), (1.0, "z")])
    assert export_srt([]) == ""


def test_plain_text_export_keeps_confirmed_utterance_order_and_skips_blanks():
    assert export_text([" First point. ", "", "Second point."]) == "First point.\nSecond point."


def test_markdown_export_formats_transcript_as_local_document():
    result = export_markdown(["First point.", "Second point."], title="Notes")
    assert result.startswith("# Notes\n\n_Exported ")
    assert "> First point.\n\n> Second point." in result


def test_empty_exports_contain_no_transcript_text():
    assert export_text(["", "  "]) == ""


def test_meeting_export_preserves_speaker_text_and_local_time():
    import time

    stamp = 1_735_689_600.0
    expected = time.strftime("%H:%M", time.localtime(stamp))
    assert export_text([(stamp, "Ana: We agreed to meet.")]) == f"[{expected}] Ana: We agreed to meet."


def test_meeting_summary_sends_confirmed_text_only(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace

    from ecoa.infrastructure.ai_cleanup import AICleaner

    captured = {}
    fake_anthropic = ModuleType("anthropic")
    monkeypatch.setitem(sys.modules, "anthropic", fake_anthropic)
    cleaner = AICleaner()

    class Messages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(stop_reason="end_turn", content=[
                SimpleNamespace(type="text", text="- Decision: launch")
            ])

    cleaner._get_client = lambda: SimpleNamespace(messages=Messages())
    transcript = "Confirmed discussion text"
    assert cleaner.summarize(transcript) == "- Decision: launch"
    assert captured["messages"] == [{
        "role": "user",
        "content": "Summarize this meeting transcript:\n<transcript>\nConfirmed discussion text\n</transcript>",
    }]
    assert "audio" not in repr(captured).lower()
    assert "open questions" in captured["system"]
    assert "[HH:MM]" in captured["system"]
