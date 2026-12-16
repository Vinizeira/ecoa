# Ecoa repository instructions

Ecoa is a Windows-first, local voice dictation desktop app written in Python 3.10-3.12. The runtime is PyQt6; audio capture uses `sounddevice`/PortAudio, speech uses `faster-whisper`/CTranslate2 or `sherpa-onnx`, and text is optionally injected into the focused application.

## Commands

Use the project virtual environment on Windows:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python run.py
```

Useful source-run variants:

```powershell
python run.py --language pt --mode typing
python run.py --model small --device cuda --compute-type float16
python run.py --background
python run.py --list-devices
python run.py --save-config
```

Tests:

```powershell
python tests\test_dictation_quality.py
python -m pytest tests/test_dictation_quality.py
python -m pytest tests/test_dictation_quality.py::test_fillers_portuguese
```

The standalone test command is the only no-extra-dependency test runner. `pytest` is not declared in `requirements.txt`.

Syntax check:

```powershell
python -m compileall -q ecoa run.py tests
```

There is no configured lint or format command.

Installer build:

```powershell
python -m pip install -r requirements.txt -r requirements-build.txt
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

The build script uses the repository venv when present, generates icons, runs PyInstaller from `packaging/ecoa.spec`, locates or installs Inno Setup, and writes `dist\installer\Ecoa-Setup-<version>.exe`. When changing the packaged version, keep `AppVersion` in `packaging/ecoa.iss` and `VERSION`/`VERSION_STR` in `packaging/ecoa.spec` aligned.

The release workflow in `.github/workflows/release.yml` builds this installer for `v*` tags or `workflow_dispatch`.

## Architecture

The pipeline is coordinated by `ecoa/runtime/orchestrator.py:Orchestrator`; `ecoa/main.py` is
the composition root and `run.py` is only a thin launcher. Ecoa
is a local desktop modular monolith; architecture changes should keep dependencies pointed
inward and preserve the worker-thread/Qt boundaries in `INTERFACES.md`.

- `ecoa/domain/`: pure transcript cleanup and vocabulary rules.
- `ecoa/application/`: pipeline contracts, ports, and transcript-processing use case.
- `ecoa/application/settings.py`: typed configuration models without persistence or environment access.
- `ecoa/infrastructure/`: audio, model, GPU, persistence, input, update, AI, and OS adapters.
- `ecoa/infrastructure/configuration.py` and `ecoa/infrastructure/paths.py`: settings persistence, environment overrides, and platform paths.
- `ecoa/runtime/orchestrator.py`: coordinates runtime services and worker threads using application contracts.
- `ecoa/events.py`, `ecoa/postprocess.py`, and `ecoa/vocabulary.py`: compatibility imports only.
- `ecoa/config.py`: compatibility facade for settings types and legacy load/save methods.
- `ecoa/presentation/` and `ecoa/ui/`: presentation; `ecoa/gui.py` is a compatibility import.
- `ecoa/main.py` remains the composition root.
- `ecoa/infrastructure/audio.py`: `AudioStreamer` captures 16 kHz mono frames, `Segmenter` applies WebRTC VAD or an energy fallback and emits partial/final `AudioSegment` objects.
- `ecoa/infrastructure/transcriber.py`: `Transcriber` loads faster-whisper/sherpa catalogue models, resolves CUDA/CPU, performs partial and final inference, and guards against silence hallucinations.
- `ecoa/domain/text_cleaner.py`: `TextCleaner` normalizes final and partial text.
- `ecoa/application/contracts.py`: shared pipeline types; `ecoa/events.py` is a compatibility facade.
- `ecoa/application/process_transcript.py`: applies domain rules and the optional final-text cleanup port.
- `ecoa/infrastructure/typer.py`: injects final text asynchronously by clipboard paste or keystroke typing.
- `ecoa/infrastructure/hotkeys.py`: owns the global pynput listener and push-to-talk press/release behavior.
- `ecoa/infrastructure/storage.py`: owns the local SQLite history database, WAL mode, and FTS5 search.
- `ecoa/presentation/overlay.py` is the classic overlay; `ecoa/ui/app_window.py` and `ecoa/ui/` implement the premium Focus/Docked UI.
- `ecoa/infrastructure/configuration.py`: `~/.ecoa/config.json` and `ECOA_*`/legacy `WF_*` environment overrides.

Follow the thread boundary in `INTERFACES.md`: the PortAudio callback, segmenter, inference, typer, and pynput listener run on worker threads. Workers communicate through bounded queues or `QtBridge` signals. Never touch widgets outside the Qt GUI thread. The queue overflow policies are intentional: drop old audio frames and pending partial segments, but never drop finals.

Model loading is asynchronous and can be lazy in background mode. A model switch keeps the current model available until the new model is loaded and atomically swapped. Language changes must not reload the model.

## Repository conventions

- Add `from __future__ import annotations` to Python modules. Keep domain independent of infrastructure and presentation; application depends inward on domain and contracts.
- Put shared pipeline types in `ecoa/application/contracts.py`; keep `ecoa/events.py` only for compatibility. Configuration dataclasses belong in `ecoa/application/settings.py`; persistence belongs in infrastructure.
- Optional native/UI dependencies must remain guarded at import time where the module is intended to be byte-compilable or testable without the desktop stack.
- PyQt slots and public GUI methods must execute on the GUI thread and must not allow exceptions to escape into the Qt event loop.
- The inference lock in `ecoa/infrastructure/transcriber.py` is required because CTranslate2 model objects and lazy transcribe generators are not safe to drive concurrently.
- Preserve back-pressure and bounded queue behavior when changing audio or segment processing.
- Audio is always mono float32 at 16 kHz for Whisper processing. Audio segments retain a monotonic `utterance_id`; partials and the final of an utterance share it.
- Text and history data are local. AI cleanup is opt-in and sends final text only; do not route audio or credentials through it.
- Configuration precedence is environment overrides over `~/.ecoa/config.json` over dataclass defaults. Structured values such as lists/dicts are not read from environment variables.
- History and runtime state use `~/.ecoa`; the packaged app's paths are kept separate from source/build artifacts.
- Add tests in `tests/test_dictation_quality.py` for dictation quality regressions (fillers, vocabulary corrections, language restriction, and project-title hints). This suite is intentionally dependency-light and can also run as a standalone script.
