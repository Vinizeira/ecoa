from ecoa.domain.corrections import RepetitionCorrectionSuggester


def _observe(suggester, text, when, *, source="mic", speaker="You", uid=1):
    return suggester.observe(
        text,
        utterance_id=uid,
        created_at=when,
        source=source,
        speaker=speaker,
        timestamp=when,
    )


def test_small_repeated_sentence_edit_matches_only_the_changed_sentence():
    suggester = RepetitionCorrectionSuggester(enabled=True)
    before = "I ordered a hot coffee for breakfast. Then I paid the cashier."
    after = "I ordered a cold coffee for breakfast. Also, I got a cookie."
    _observe(suggester, before, 1.0)

    match = _observe(suggester, after, 2.0, uid=2)

    assert match is not None
    assert match.previous_text[match.previous_span_start:match.previous_span_end] == (
        "I ordered a hot coffee for breakfast."
    )
    assert match.corrected_text == "I ordered a cold coffee for breakfast."
    assert match.current_residual_text == "Also, I got a cookie."
    assert match.previous_utterance_id == 1
    assert match.current_utterance_id == 2


def test_exact_repetition_and_materially_different_sentence_stay_separate():
    for before, after in (
        ("We should meet at the station tomorrow morning.",
         "We should meet at the station tomorrow morning."),
        ("We should meet at the station tomorrow morning.",
         "The weather forecast says it will rain all afternoon."),
    ):
        suggester = RepetitionCorrectionSuggester(enabled=True)
        _observe(suggester, before, 1.0)
        assert _observe(suggester, after, 2.0, uid=2) is None


def test_short_edits_and_multiple_possible_sentence_pairs_are_ambiguous():
    suggester = RepetitionCorrectionSuggester(enabled=True)
    _observe(suggester, "I like tea.", 1.0)
    assert _observe(suggester, "I like coffee.", 2.0, uid=2) is None

    suggester.reset()
    _observe(suggester,
             "We ordered a hot coffee for breakfast. We ordered a hot coffee for lunch.", 1.0)
    assert _observe(suggester,
                    "We ordered a cold coffee for breakfast. We ordered a cold coffee for lunch.",
                    2.0, uid=2) is None


def test_match_requires_adjacent_same_source_and_speaker_within_window():
    for changed in (
        {"source": "loopback", "speaker": "Ana", "timestamp": 2.0},
        {"source": "mic", "speaker": "Ana", "timestamp": 2.0},
        {"source": "mic", "speaker": "You", "timestamp": 6.01},
    ):
        suggester = RepetitionCorrectionSuggester(enabled=True)
        _observe(suggester, "We should meet at the station tomorrow morning.", 1.0)
        assert suggester.observe(
            "We should meet at the station tomorrow evening.",
            utterance_id=2,
            created_at=changed["timestamp"],
            timestamp=changed["timestamp"],
            **{k: v for k, v in changed.items() if k != "timestamp"},
        ) is None


def test_disabled_by_default_and_partials_do_not_train():
    disabled = RepetitionCorrectionSuggester()
    _observe(disabled, "We should meet at the station tomorrow morning.", 1.0)
    assert _observe(disabled, "We should meet at the station tomorrow evening.", 2.0, uid=2) is None

    enabled = RepetitionCorrectionSuggester(enabled=True)
    _observe(enabled, "We should meet at the station tomorrow morning.", 1.0)
    assert enabled.observe(
        "We should meet at the station tomorrow evening.", utterance_id=2, created_at=2.0,
        source="mic", speaker="You", timestamp=2.0, is_final=False,
    ) is None
    assert _observe(enabled, "We should meet at the station tomorrow evening.", 2.0, uid=2) is not None
