"""Unit tests: filler removal, vocabulary correction, language restriction, title hints.

Run with pytest, or without it: ``python tests/test_dictation_quality.py``.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ecoa.domain.text_cleaner import TextCleaner  # noqa: E402
from ecoa.infrastructure.transcriber import choose_language  # noqa: E402
from ecoa.domain.vocabulary import (  # noqa: E402
    apply_corrections,
    parse_entries,
    project_from_title,
    prompt_terms,
)


def _clean(text: str, lang: str | None, fillers: bool = True) -> str:
    c = TextCleaner(language=lang)
    c.remove_fillers = fillers
    return c.clean(text)


# ----------------------------------------------------------------------------- fillers
def test_fillers_portuguese() -> None:
    assert _clean("é... eu acho que ãh a gente pode ir", "pt") == "Eu acho que a gente pode ir."
    assert _clean("Tipo, eu fui lá ontem", "pt") == "Eu fui lá ontem."
    # real words survive
    assert _clean("eu tenho um carro", "pt") == "Eu tenho um carro."
    assert _clean("que tipo de carro é esse", "pt") == "Que tipo de carro é esse."
    assert _clean("isso é bom", "pt") == "Isso é bom."


def test_fillers_english() -> None:
    assert _clean("um, so uh I think we should go", "en") == "So I think we should go."
    assert _clean("Like, it was great", "en") == "It was great."
    assert _clean("I like it", "en") == "I like it."


def test_fillers_spanish() -> None:
    assert _clean("Este, mañana voy a la playa", "es") == "Mañana voy a la playa."
    assert _clean("ehm creo que sí", "es") == "Creo que sí."
    assert _clean("este libro es bueno", "es") == "Este libro es bueno."


def test_fillers_toggle_off() -> None:
    assert _clean("uh I think so", "en", fillers=False) == "Uh I think so."


def test_language_specific_fillers_stay_in_other_languages() -> None:
    # "tipo," is only a filler in Portuguese
    assert _clean("Tipo, a new type", "en") == "Tipo, a new type."


# ----------------------------------------------------------------------------- vocabulary
def test_vocabulary_corrections() -> None:
    entries = parse_entries([
        {"phrase": "Kubernetes", "heard_as": "cuber netes, kubernets"},
        {"phrase": "Ecoa", "heard_as": "eco a; ecoá"},
        {"phrase": "PyQt6", "heard_as": ""},
        {"phrase": "  ", "heard_as": "ignored"},
    ])
    assert [e.phrase for e in entries] == ["Kubernetes", "Ecoa", "PyQt6"]
    assert apply_corrections("subi no cuber netes ontem", entries) == "subi no Kubernetes ontem"
    assert apply_corrections("Cuber-Netes e kubernets", entries) == "Kubernetes e Kubernetes"
    assert apply_corrections("abri o eco a e o ecoá", entries) == "abri o Ecoa e o Ecoa"
    assert apply_corrections("uso pyqt6 aqui", entries) == "uso PyQt6 aqui"
    # word boundaries: no partial-word replacement
    assert apply_corrections("ecoando e ecoar", entries) == "ecoando e ecoar"


def test_prompt_terms_dedupe() -> None:
    entries = parse_entries([{"phrase": "Ecoa"}, {"phrase": "ecoa"}, {"phrase": "Whisper"}])
    assert prompt_terms(entries, ["Whisper", "Orca"]) == ["Ecoa", "Whisper", "Orca"]


# ----------------------------------------------------------------------------- language
def test_choose_language_restricts_to_allowed() -> None:
    allowed = ["en", "pt", "es"]
    # Galician detected for Portuguese speech -> Portuguese
    assert choose_language([("gl", 0.55), ("pt", 0.30), ("es", 0.10)], allowed) == "pt"
    # Italian / Catalan for Spanish -> Spanish
    assert choose_language([("it", 0.4), ("ca", 0.3), ("es", 0.2), ("pt", 0.05)], allowed) == "es"
    assert choose_language([("en", 0.9), ("pt", 0.05)], allowed) == "en"


def test_choose_language_sticky_previous() -> None:
    allowed = ["en", "pt", "es"]
    # close call: the previous language wins
    assert choose_language([("es", 0.42), ("pt", 0.40)], allowed, previous="pt") == "pt"
    # clear switch: the new language wins
    assert choose_language([("en", 0.80), ("pt", 0.15)], allowed, previous="pt") == "en"


def test_choose_language_fallbacks() -> None:
    assert choose_language([("ja", 0.9)], ["en", "pt", "es"], previous="es") == "es"
    assert choose_language(None, ["en", "pt", "es"]) == "en"
    assert choose_language([("en", 1.0)], []) is None


# ----------------------------------------------------------------------------- window title
def test_project_from_title() -> None:
    assert project_from_title("main.py - Whisper - Visual Studio Code") == "Whisper"
    assert project_from_title("● app.tsx — my-repo — Cursor") == "my-repo"
    assert project_from_title("Whisper [WSL: Ubuntu] - Visual Studio Code") == "Whisper"
    assert project_from_title("ecoa – transcriber.py") is None          # unknown app
    assert project_from_title("YouTube - Google Chrome") is None
    assert project_from_title("") is None



def test_emoji_voice_phrases_portuguese() -> None:
    assert _clean("emoji cora\u00e7\u00e3o", "pt") == "\u2764\uFE0F."
    assert _clean("emoji sorrindo", "pt") == "\U0001F600."
    assert _clean("emoji foguete", "pt") == "\U0001F680."
    assert _clean("eu gostei emoji cora\u00e7\u00e3o", "pt") == "Eu gostei \u2764\uFE0F."
    assert _clean("isso \u00e9 bom, emoji sorrindo, demais", "pt") == "Isso \u00e9 bom, \U0001F600, demais."
    assert _clean("emoji cora\u00e7\u00e3o emoji foguete", "pt") == "\u2764\uFE0F \U0001F680."


def test_emoji_voice_phrases_preserve_casing_and_literal_text() -> None:
    assert _clean("Emoji Cora\u00e7\u00e3o", "pt") == "\u2764\uFE0F."
    assert _clean("isso \u00e9 um emoji", "pt") == "Isso \u00e9 um emoji."
    assert _clean("ela disse emoji mas n\u00e3o nome", "pt") == "Ela disse emoji mas n\u00e3o nome."
    assert _clean("emoji unicornio", "pt") == "Emoji unicornio."
    assert _clean("emoji sorrindo!", "pt") == "\U0001F600!"

if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {name}: {exc!r}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


def test_final_reuses_language_detected_on_its_own_partial() -> None:
    import types

    import numpy as np

    from ecoa.application.contracts import AudioSegment
    from ecoa.application.settings import ModelConfig
    from ecoa.infrastructure.transcriber import Transcriber

    calls: list[str | None] = []

    def transcribe(audio, **kw):
        calls.append(kw.get("language"))
        info = types.SimpleNamespace(language="pt", language_probability=0.9,
                                     all_language_probs=[("pt", 0.9), ("en", 0.1)])
        return [], info

    t = Transcriber(ModelConfig(model_size="small"))
    t._model = types.SimpleNamespace(transcribe=transcribe)
    audio = np.zeros(32000, np.float32)                       # 2 s: long enough to trust detection
    t.transcribe(AudioSegment(1, audio[:8000], False))        # 0.5 s partial: too short, detects once
    t.transcribe(AudioSegment(1, audio, False))               # 2 s partial: detects for utterance 1
    t.transcribe(AudioSegment(1, audio, True))                # its final: no detection pass
    t.transcribe(AudioSegment(2, audio, True))                # no partial decided it: detects
    assert calls == [None, None, "pt", None]


def test_final_drops_previous_final_tail_in_another_language() -> None:
    import types

    import numpy as np

    from ecoa.application.contracts import AudioSegment
    from ecoa.application.settings import ModelConfig
    from ecoa.infrastructure.transcriber import Transcriber

    calls: list[tuple[str | None, str | None]] = []
    state = {"lang": "es", "text": "Entonces, yo estoy"}

    def transcribe(audio, **kw):
        calls.append((kw.get("language"), kw.get("initial_prompt")))
        info = types.SimpleNamespace(language=state["lang"], language_probability=0.95,
                                     all_language_probs=[(state["lang"], 0.95), ("en", 0.05)])
        return [types.SimpleNamespace(text=state["text"])], info

    audio = np.zeros(32000, np.float32)                       # 2 s
    # Locked language: the Spanish final's text must not prompt the Portuguese one.
    t = Transcriber(ModelConfig(model_size="small"))
    t._model = types.SimpleNamespace(transcribe=transcribe)
    t.set_language("es")
    t.transcribe(AudioSegment(1, audio, True))
    t.set_language("pt")
    state["text"] = "Tudo bem com voce"
    t.transcribe(AudioSegment(2, audio, True), prompt="Entonces, yo estoy")
    assert calls[-1][0] == "pt" and "Entonces" not in (calls[-1][1] or "")
    t.transcribe(AudioSegment(3, audio, True), prompt="Tudo bem com voce")
    assert calls[-1][0] == "pt" and "Tudo bem" in (calls[-1][1] or "")

    # Auto-detect: the final detects pt after a Spanish final; the decode that returns text has no Spanish tail.
    calls.clear()
    state.update(lang="es", text="Entonces, yo estoy")
    t = Transcriber(ModelConfig(model_size="small"))
    t._model = types.SimpleNamespace(transcribe=transcribe)
    t.transcribe(AudioSegment(1, audio, True))
    state.update(lang="pt", text="Tudo bem com voce")
    ev = t.transcribe(AudioSegment(2, audio, True), prompt="Entonces, yo estoy")
    assert calls[-1][0] == "pt" and "Entonces" not in (calls[-1][1] or ""), calls
    assert "Tudo bem" in ev.text and ev.language == "pt"
