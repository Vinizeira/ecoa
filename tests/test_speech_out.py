from ecoa.application.settings import HotkeyConfig
from ecoa.infrastructure.speech_out import SpeechOut


class FakeVoice:
    def __init__(self):
        self.spoken, self.state = [], 0
        self.Status = self

    @property
    def RunningState(self):
        return self.state

    def Speak(self, text, flags):
        if text:
            self.spoken.append(text)
            self.state = 2
        else:
            self.state = 1


def test_toggle_starts_then_stops():
    v = FakeVoice()
    s = SpeechOut(v)
    assert s.toggle("Olá") is True and v.spoken == ["Olá"]
    assert s.toggle("Olá") is False and v.state == 1  # second trigger stops
    assert s.toggle("Olá") is True and len(v.spoken) == 2


def test_nothing_to_read():
    v = FakeVoice()
    s = SpeechOut(v)
    assert s.toggle("") is False and s.toggle("  ") is False and v.spoken == []


def test_unavailable_does_not_crash():
    s = SpeechOut()
    s.available = False
    assert s.toggle("x") is False


def test_hotkey_default_is_unique():
    h = HotkeyConfig()
    vals = [h.push_to_talk, h.toggle_listen, h.toggle_mode, h.toggle_visibility, h.read_aloud]
    assert len(set(vals)) == len(vals)


def test_plain_text_flag_and_one_failure_keeps_it_available():
    class Flaky(FakeVoice):
        def __init__(self):
            super().__init__()
            self.flags, self.fail = [], True

        def Speak(self, text, flags):
            self.flags.append(flags)
            if self.fail and text:
                self.fail = False
                raise OSError("device busy")
            super().Speak(text, flags)

    v = Flaky()
    s = SpeechOut(v)
    assert s.toggle("<3 valeu") is False and s.available
    assert s.toggle("<3 valeu") is True and v.flags[-1] & 16   # SVSFIsNotXML: never parsed as XML
