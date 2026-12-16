from __future__ import annotations

import queue
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ecoa.infrastructure.typer import TextTyper


def _queued_typer() -> TextTyper:
    typer = TextTyper.__new__(TextTyper)
    typer._q = queue.Queue()
    typer._partial_queue_lock = threading.Lock()
    typer._pending_partials = {}
    typer._queued_partials = set()
    return typer


class PartialQueueTests(unittest.TestCase):
    def test_pending_updates_for_an_utterance_coalesce_to_latest_text(self) -> None:
        typer = _queued_typer()

        typer.update_partial(12, "hello wor")
        typer.update_partial(12, "hello world")

        self.assertEqual(typer._q.qsize(), 1)
        token = typer._q.get_nowait()
        self.assertEqual(token, ("partial", 12))
        self.assertEqual(typer._take_partial(token[1]), "hello world")

    def test_final_discards_pending_partial_but_keeps_queue_order(self) -> None:
        typer = _queued_typer()

        typer.update_partial(12, "unfinished")
        typer.finalize_partial(12, "final text")

        partial = typer._q.get_nowait()
        self.assertEqual(partial, ("partial", 12))
        self.assertIsNone(typer._take_partial(partial[1]))
        self.assertEqual(typer._q.get_nowait(), ("final", 12, "final text"))

    def test_different_utterances_keep_independent_partial_tokens(self) -> None:
        typer = _queued_typer()

        typer.update_partial(12, "first")
        typer.update_partial(13, "second")

        self.assertEqual(typer._q.get_nowait(), ("partial", 12))
        self.assertEqual(typer._q.get_nowait(), ("partial", 13))
        self.assertEqual(typer._take_partial(12), "first")
        self.assertEqual(typer._take_partial(13), "second")


class ClipboardPasteTests(unittest.TestCase):
    def _typer(self, previous: str | None) -> tuple[TextTyper, MagicMock]:
        typer = TextTyper.__new__(TextTyper)
        clipboard = MagicMock()
        clipboard.get.return_value = previous
        clipboard.set.return_value = True
        typer._clipboard = clipboard
        typer._kb = MagicMock()
        typer._ctl = MagicMock()
        return typer, clipboard

    @patch("ecoa.infrastructure.typer.time.sleep")
    def test_clears_transcription_when_previous_clipboard_was_not_text(
        self, _sleep: MagicMock
    ) -> None:
        typer, clipboard = self._typer(None)

        self.assertTrue(typer._paste("private dictation"))

        self.assertEqual(clipboard.set.call_args_list[0].args, ("private dictation",))
        self.assertEqual(clipboard.set.call_args_list[-1].args, ("",))

    @patch("ecoa.infrastructure.typer.time.sleep")
    def test_restores_previous_text_if_paste_raises(self, _sleep: MagicMock) -> None:
        typer, clipboard = self._typer("existing text")
        typer._ctl.pressed.side_effect = RuntimeError("paste failed")

        with self.assertRaisesRegex(RuntimeError, "paste failed"):
            typer._paste("private dictation")

        self.assertEqual(clipboard.set.call_args_list[-1].args, ("existing text",))


if __name__ == "__main__":
    unittest.main()
