"""Offline read-aloud through the Windows SAPI voice (comtypes). On demand only; toggle on re-trigger."""
from __future__ import annotations

import logging
import sys
from typing import Any

log = logging.getLogger(__name__)

_ASYNC, _PURGE, _NOT_XML = 1, 2, 16  # SVSFlagsAsync, SVSFPurgeBeforeSpeak, SVSFIsNotXML


class SpeechOut:
    """`toggle(text)` speaks asynchronously, or stops if already speaking. Never raises."""

    def __init__(self, voice: Any = None) -> None:
        self._voice = voice  # injectable for tests; lazily created SAPI.SpVoice otherwise
        self._speaking = False
        self.available = voice is not None or sys.platform == "win32"

    def _sapi(self) -> Any:
        if self._voice is None:
            import comtypes.client

            v = comtypes.client.CreateObject("SAPI.SpVoice")
            for tok in v.GetVoices():
                if "pt-br" in tok.GetDescription().lower() or "portug" in tok.GetDescription().lower():
                    v.Voice = tok
                    break
            self._voice = v
        return self._voice

    def is_speaking(self) -> bool:
        if self._speaking:
            try:  # RunningState 2 == speaking; async speech ends without a callback
                self._speaking = self._voice.Status.RunningState == 2
            except Exception:
                self._speaking = False
        return self._speaking

    def stop(self) -> None:
        try:
            self._voice.Speak("", _ASYNC | _PURGE)
        except Exception:
            log.debug("speech stop failed", exc_info=True)
        self._speaking = False

    def toggle(self, text: str) -> bool:
        """Returns True if speech started. Empty text / unavailable SAPI does nothing."""
        if not self.available:
            return False
        if self.is_speaking():
            self.stop()
            return False
        if not (text or "").strip():
            return False
        try:
            voice = self._sapi()
        except Exception:
            log.warning("read-aloud unavailable", exc_info=True)
            self.available = False
            return False
        try:
            voice.Speak(text, _ASYNC | _PURGE | _NOT_XML)
            self._speaking = True
            return True
        except Exception:  # one bad call (busy device) must not turn the feature off
            log.warning("read-aloud failed", exc_info=True)
            return False
