# 🎙️ Ecoa

> Real-time voice-to-text for the Windows desktop. Hold a hotkey, speak, and your words are typed into whatever app has focus — or shown live in a floating overlay. Everything runs locally with faster-whisper: no audio ever leaves your PC.

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12-blue?style=for-the-badge" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/PyQt6-GUI-41CD52?style=for-the-badge" alt="PyQt6" />
  <img src="https://img.shields.io/badge/faster--whisper-CTranslate2-orange?style=for-the-badge" alt="faster-whisper" />
  <img src="https://img.shields.io/badge/CUDA-optional-76B900?style=for-the-badge" alt="CUDA optional" />
  <img src="https://img.shields.io/badge/Windows-11-0078D6?style=for-the-badge" alt="Windows 11" />
  <img src="https://img.shields.io/badge/Status-In%20Development-yellow?style=for-the-badge" alt="Status: In Development" />
</p>

---

## 📌 About the Project

This project was built independently as part of my journey into audio processing and desktop apps with Python. The goal is to go beyond tutorials and build something I use every day: a dictation tool that is fast, private and stays out of the way.

Ecoa is **100% local**. The microphone is captured, segmented and transcribed on your own machine; nothing is sent to any server, and the history lives in a SQLite file in your home folder.

Every decision in this project — from the audio pipeline to the UI — was made intentionally and can be explained.

---

## 🚀 Features

### Implemented

- 🔒 **100% local and private:** transcription runs on-device (faster-whisper or sherpa-onnx); no audio ever leaves the PC.
- 🫥 **Tray-first and lightweight:** start hidden in the tray with `--background`; the model loads only when you show the window or start listening, and is freed after 5/10/30 minutes idle. Closing the window never quits — use *Sair do Ecoa* in the tray menu.
- 🦇 **Meet Eco:** a bat mascot that reacts to what Ecoa is doing (listening, speaking, processing, success, error, sleeping).
- 🧩 **Speech models catalogue:** pick Whisper (Small, Large v3 Turbo, …), NVIDIA Parakeet / Nemotron or SenseVoice in *Settings → Modelos de voz*, with verified downloads and a background model switch that keeps the current model working until the new one is ready.
- 🎤 **Microphone, words and cleanup:** choose the input device with a level test, auto-stop after silence, drop filler words ("é…", "tipo", "um"), add your own vocabulary, and optionally clean up punctuation and numbers with the Claude API (*opt-in; only the transcribed **text** is sent, never audio*).
- ⚡ **Live previews + finals:** gray partial text appears while you speak (a new preview every 1 s) and is replaced by the final transcript when you pause.
- 🎯 **Push-to-talk typing:** hold a hotkey, speak, release — the text is pasted (or typed) into the focused application.
- 🪟 **Two modes:** *Overlay* shows the transcript in Ecoa's own window; *Typing* injects it into the active app.
- 🧠 **Voice activity detection:** WebRTC VAD (with an energy-based fallback) cuts speech into utterances, with a 300 ms pre-roll so the first word is never clipped.
- 🧹 **Text cleanup:** a post-processing step tidies each final transcript before it is shown or typed.
- 🗂️ **History:** every final transcript is stored in a local SQLite database.
- 🎨 **Premium UI:** glass-style *Focus* pill and *Docked* window, settings modal, tray menu and toasts (a simple classic overlay is available with `--ui classic`).
- 🚀 **Optional NVIDIA acceleration:** CUDA with float16 gives ~20x faster inference than CPU; the app registers the cuBLAS/cuDNN wheel folders itself, so no system CUDA install is needed.
- ⌨️ **Editable global hotkeys:** work from any application and are re-registered live when you change them in *Settings → Atalhos* (with conflict validation).

### Possible Future Improvements

- 🐧 Linux and macOS support (hotkeys and text injection currently target Windows).
- 🌐 Per-app profiles (language, mode, model).
- ✍️ Code-signed installer to remove the SmartScreen warning.

---

## 🖼️ Screenshots

| Focus mode — speaking | Docked — full history |
|:---:|:---:|
| <img src="design/renders/modo-focus-falando.png" alt="Focus mode while speaking" width="420" /> | <img src="design/renders/docked-historico-completo.png" alt="Docked window with the full history" width="420" /> |
| Compact pill with live partial text | Full transcript history |

| Settings | Brand |
|:---:|:---:|
| <img src="design/renders/configuracoes-modal.png" alt="Settings modal" width="420" /> | <img src="design/renders/marca-ecoa.png" alt="Ecoa brand" width="420" /> |
| Model, language, microphone and hotkeys | The Ecoa identity |

---

## 🏗️ Architecture

```text
Microphone
   │  PortAudio callback
   ▼
AudioStreamer ──frames──▶ audio_q (bounded, ~60 s)
                              │
                              ▼
                  VAD ──▶ Segmenter          (segmenter thread)
                              │  AudioSegment (partial / final)
                              ▼
                         segment_q (bounded, 16)
                              │
                              ▼
                 Transcriber ──▶ TextCleaner  (inference thread)
                              │
        ┌─────────────────────┼──────────────────────┐
        ▼                     ▼                      ▼
  UI via Qt signal      TextTyper thread       HistoryStore
  (GUI thread)          (Typing mode,          (SQLite, finals)
                         finals only)

pynput listener thread ──▶ HotkeyManager ──▶ Qt signals / Orchestrator
Model loading runs on its own background thread, so the UI is usable immediately.
```

**Thread model:** nothing slow ever runs on the GUI thread, and no widget is touched outside it — every cross-thread hop is a bounded queue or a Qt signal. The queues apply back-pressure (the oldest audio frames are dropped) instead of letting memory or latency grow without limit.

---

## 📦 Project Structure

```text
ecoa/
├── run.py                  # launcher: python run.py [flags]
├── requirements.txt
├── INTERFACES.md           # contracts between pipeline stages
├── ecoa/
│   ├── main.py             # Orchestrator, threads, CLI
│   ├── audio.py            # AudioStreamer, VAD, Segmenter
│   ├── transcriber.py      # faster-whisper wrapper
│   ├── model_catalog.py    # speech-model catalogue (Whisper, Parakeet, ...)
│   ├── model_download.py   # verified model downloads
│   ├── sherpa_backend.py   # sherpa-onnx backend
│   ├── vocabulary.py       # custom words and filler removal
│   ├── ai_cleanup.py       # optional text-only Claude cleanup
│   ├── postprocess.py      # TextCleaner
│   ├── typer.py            # TextTyper (paste / keystrokes)
│   ├── hotkeys.py          # global hotkeys (pynput)
│   ├── storage.py          # HistoryStore (SQLite)
│   ├── config.py           # dataclass config + config.json
│   ├── events.py           # AppState, AudioSegment, TranscriptEvent...
│   ├── gui.py              # OverlayGUI
│   └── ui/                 # premium UI
│       ├── app_window.py
│       ├── windows.py
│       ├── ui_components.py
│       ├── mascot.py       # Eco, the bat mascot
│       ├── empty_state.py  # empty state and keycaps
│       ├── history.py      # history cards
│       ├── settings_dialog.py / settings_sections.py
│       ├── theme.py
│       ├── icons.py
│       ├── styles.qss
│       └── assets/         # icons, mascot SVGs, app icon
├── docs/
│   ├── TECNICO.md          # technical deep dive (pt-BR)
│   ├── UI_DESIGN.md        # design system (pt-BR)
│   └── INSTALACAO.md       # install guide (pt-BR)
├── CHANGELOG.md
├── design/                 # brand assets, renders, Figma-style source
└── packaging/              # Windows installer
```

---

## ⬇️ Installation

### Windows installer (recommended)

1. Download `Ecoa-Setup-0.1.1.exe` from the [Releases](https://github.com/Vinizeira/ecoa/releases) page.
2. Run it and follow the wizard.

> The installer is not code-signed yet, so Windows SmartScreen may warn you. Click **More info → Run anyway**.

**Optional NVIDIA acceleration:** with an NVIDIA GPU, Ecoa can run on CUDA for much lower latency. See [docs/INSTALACAO.md](docs/INSTALACAO.md) for the steps.

### Run from source

```bash
git clone https://github.com/Vinizeira/ecoa.git
cd ecoa

python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# Optional: NVIDIA GPU (no system CUDA install needed)
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"

python run.py --language pt
```

Tested with Python 3.10–3.12. The first run downloads the Whisper model (`small` by default).

---

## ⌨️ Usage

### Hotkeys

| Action | Default hotkey |
|--------|----------------|
| Push-to-talk (hold) | `Ctrl + Alt + Space` |
| Start / stop continuous listening | `Ctrl + Alt + L` |
| Toggle mode (Overlay ⇄ Typing) | `Ctrl + Alt + M` |
| Show / hide the window | `Ctrl + Alt + E` |

All four are editable in **Settings → Atalhos** (click the field and press the combination; conflicts and reserved Windows shortcuts are rejected) and take effect immediately. They are stored in `~/.ecoa/config.json` (`HotkeyConfig`), together with the typing method (`paste` via clipboard, or `type` via keystrokes).

### Tray and background mode

- `Ecoa.exe --background` (what *Start Ecoa with Windows* registers) starts with only the tray icon: no window and no model in memory.
- Click the tray icon to show/hide the window; double-click opens the full (docked) view; `Ctrl + Alt + E` does the same from the keyboard.
- The first time you hide the window, a notice tells you Ecoa keeps running in the tray.

### Speech models, microphone, words and cleanup

- **Modelos de voz:** download and switch models from the catalogue; the language option never reloads the model.
- **Microfone:** input device, level test and optional auto-stop after silence. If the microphone fails, the error banner offers *Tentar de novo* and *Escolher microfone*.
- **Palavras:** filler-word removal and a custom vocabulary (names, acronyms) used as a hint for the model and as spelling fixes.
- **Limpeza com IA (off by default):** sends only the final text to the Claude API using your own API key, stored in the Windows Credential Manager. If the call fails or is slow, the original text is inserted.

### Modes

- **Overlay:** the transcript appears in Ecoa's window; nothing is typed.
- **Typing:** each final transcript is injected into the focused application.
- **Push-to-talk always types** into the focused app: holding the hotkey switches to Typing for the duration and restores your previous mode on release.

### Command-line flags

| Flag | Description |
|------|-------------|
| `--model` | `tiny`, `base`, `small`, `medium`, `large-v3`, `distil-large-v3` |
| `--language` | Force a language, e.g. `pt` or `en` (default: auto-detect) |
| `--device` | `auto`, `cpu` or `cuda` |
| `--compute-type` | `int8`, `int8_float16`, `float16` or `float32` |
| `--mic` | Input device index or name substring |
| `--mode` | `overlay` or `typing` |
| `--background`, `--minimized` | Start hidden in the system tray (no window, model loaded on demand) |
| `--ui` | `premium` (default, glass Focus/Docked UI) or `classic` (simple overlay card) |
| `--list-devices` | List microphones and exit |
| `--save-config` | Write the effective config and exit |
| `-v`, `--verbose` | Verbose logging |

---

## ⚡ Performance

Measured on an **NVIDIA RTX 4060 Laptop GPU** with the `small` model:

| Device | Previews | Finals | Real-time factor |
|--------|----------|--------|------------------|
| CUDA (float16) | ~0.1 s | ~0.2–0.26 s | ~0.03–0.09 |
| CPU (int8) | ~2.3 s | ~2.7 s | — |

Results will vary with hardware, model size and utterance length.

---

## 📚 Documentation

- [docs/TECNICO.md](docs/TECNICO.md) — technical deep dive: pipeline, threading, VAD and tuning (pt-BR)
- [docs/UI_DESIGN.md](docs/UI_DESIGN.md) — design system (pt-BR)
- [docs/INSTALACAO.md](docs/INSTALACAO.md) — install guide (pt-BR)
- [CHANGELOG.md](CHANGELOG.md) — release notes

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).

---

## 👨‍💻 Author

Developed by **Vinicius** — [GitHub](https://github.com/Vinizeira)
