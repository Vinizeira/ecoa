# 🎙️ Ecoa

<p align="left"><b>🇺🇸 English</b> | <a href="README.pt-BR.md">🇧🇷 Português</a></p>

> Real-time, private voice dictation for Windows — hold a hotkey or listen continuously, then see the transcript or type it into the active application.

<p align="left">
  <img src="https://img.shields.io/badge/Python-3.12-blue?style=for-the-badge" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/PyQt6-GUI-41CD52?style=for-the-badge" alt="PyQt6" />
  <img src="https://img.shields.io/badge/faster--whisper-CTranslate2-orange?style=for-the-badge" alt="faster-whisper" />
  <img src="https://img.shields.io/badge/sherpa--onnx-Models-5C6BC0?style=for-the-badge" alt="sherpa-onnx" />
  <img src="https://img.shields.io/badge/Windows-10%2F11-0078D6?style=for-the-badge" alt="Windows" />
  <img src="https://img.shields.io/badge/Version-0.1.12-8A2BE2?style=for-the-badge" alt="Version 0.1.12" />
  <img src="https://img.shields.io/badge/License-GPL%20v3-blue?style=for-the-badge" alt="License: GPL v3" />
  <img src="https://img.shields.io/badge/Status-In%20Development-yellow?style=for-the-badge" alt="Status: In Development" />
</p>

<p align="center">
  <img src="docs/images/readme-hero.png" alt="Ecoa voice dictation for Windows" width="100%">
</p>

---

## 🎬 Demo

https://github.com/user-attachments/assets/542594f9-ec1d-4e0c-a46b-dcc03bc32240

<p align="center"><sub>2-minute walkthrough: the real app transcribing on a local GPU, the overlay and typing modes, the docked view and privacy. Can't see the player? <a href="https://raw.githubusercontent.com/Vinizeira/ecoa/develop/docs/media/ecoa-launch.mp4">Download the MP4</a>.</sub></p>

---

## 📌 About the Project

Ecoa is a Windows-first voice dictation desktop app built with Python and PyQt6. It captures 16 kHz mono audio, segments speech locally, and transcribes it with faster-whisper/CTranslate2 or sherpa-onnx models.

All audio and dictation data stay on the PC. History and configuration are stored locally, and optional AI cleanup sends only final transcript text to Claude when explicitly enabled.

<p align="center">
  <img src="docs/images/readme-how-it-works.png" alt="How Ecoa captures, transcribes, and inserts voice dictation" width="100%">
</p>

---

## 🚀 Features

<p align="center">
  <img src="docs/images/readme-modes.png" alt="Ecoa overlay and typing modes" width="100%">
</p>

- 🪟 **Overlay and typing modes:** show live transcripts in Ecoa or inject final text into the application with keyboard focus.
- 🧲 **Tray-first operation:** start hidden with `--background`; the tray keeps Ecoa running without loading a speech model until it is needed.
- ⌨️ **Push-to-talk:** hold `Ctrl + Alt + Space`, speak, and release to insert text into the active application.
- 🎛️ **Global hotkeys:** start/stop listening, switch modes, and show/hide Ecoa from any application. Defaults and conflicts are handled in Settings.
- 🎤 **Microphone control:** choose an input device, test its level, and optionally stop listening after a period of silence.
- 🧠 **Speech model selection:** choose from the built-in catalogue, including Whisper, Parakeet, Nemotron, and SenseVoice models.
- 🗣️ **Vocabulary and fillers:** add custom words or corrections, remove common filler words, and optionally use the active window title as a transcription hint.
- **Sentence corrections:** optionally enable repetition detection in Words settings; repeat the corrected sentence naturally, and Ecoa replaces a high-confidence match in transcript history with an Undo action. Ambiguous repeats stay as separate entries, and typing mode keeps both utterances.
- **Writing profiles and templates:** choose a writing profile and manage reusable, multi-line templates locally in Settings.
- **Meeting notes:** request a confirmed text-only summary or export the transcript to local TXT/Markdown or SRT subtitles with timestamps and speaker labels.
- **Review and performance:** low-confidence transcripts are marked for review, and local inference time and real-time factor are shown with each final.
- **Pill placement:** change the pill position from its context and quick menus, with the selected edge shown and saved immediately.
- ✨ **Live transcription:** WebRTC VAD or an energy fallback segments speech and emits partial previews before final transcripts.
- 🧹 **Optional AI cleanup:** with the feature enabled, send final text only to the Anthropic Claude API; audio is never uploaded.
- 🗂️ **Local history:** search and copy transcripts stored in a local SQLite database.
- 🦇 **Premium interface:** Focus and Docked views, live status, history cards, Settings, tray actions, toasts, and an Eco bat mascot.
- ⚡ **Optional NVIDIA acceleration:** download only the required cuBLAS/cuDNN DLLs, approximately 570 MB, instead of bundling the large CUDA runtime.

### Possible Future Improvements

- 🐧 Linux and macOS support.
- 🪟 Per-app dictation profiles.
- 🔏 Signed installers and updates.

---

## 📸 Screenshots

<p align="center">
  <img src="docs/images/readme-screens.png" alt="Ecoa desktop interface screenshots" width="100%">
</p>

---

## 🦇 Meet Eco

<p align="center">
  <img src="docs/images/readme-mascot.png" alt="Eco, the Ecoa bat mascot in idle, listening, speaking, processing, success, error, and sleeping states" width="100%">
</p>

---

## 🏗️ Architecture

```text
Microphone
   │ PortAudio callback
   ▼
AudioStreamer ── bounded frames ──▶ Segmenter ──▶ Inference thread
   16 kHz mono                         WebRTC VAD        │
                                        or fallback     ▼
                                                    Transcriber
                                                        │
                                        ┌───────────────┼───────────────┐
                                        ▼               ▼               ▼
                                   TextCleaner      TextTyper       Local SQLite
                                   final/partial     final text        history
                                        │
                                        ▼
                              QtBridge ──▶ PyQt6 GUI thread

Global pynput listener ──▶ HotkeyManager ──▶ Orchestrator / QtBridge
```

The PortAudio callback, segmenter, inference, text injection, and pynput listener run on worker threads. Cross-thread communication uses bounded queues or Qt signals; UI widgets are touched only on the Qt GUI thread.

---

## ⌨️ Hotkeys

| Action | Default |
|---|---|
| Push-to-talk | `Ctrl + Alt + Space` |
| Start / stop listening | `Ctrl + Alt + L` |
| Toggle Overlay / Typing | `Ctrl + Alt + M` |
| Show / hide Ecoa | `Ctrl + Alt + E` |

All shortcuts are editable in **Settings → Atalhos** and re-register while Ecoa is running.

---

## 🧠 Speech Models

| Model | Backend | Typical use |
|---|---|---|
| Whisper Small | faster-whisper | Balanced default for Portuguese, English, and Spanish |
| Whisper Large v3 Turbo | faster-whisper | Highest-quality Whisper option; fastest large model |
| Whisper Tiny | faster-whisper | Small and fast; lower accuracy |
| Parakeet TDT v3 | sherpa-onnx | European languages, including Portuguese, English, and Spanish |
| Parakeet Unified EN | sherpa-onnx | English with punctuation |
| Nemotron 3.5 ASR | sherpa-onnx | Streaming, multilingual speech |
| SenseVoice Small | sherpa-onnx | Fast Chinese, Cantonese, Japanese, Korean, and English |

Models are downloaded into the local Ecoa data directory and verified before use. Switching models keeps the current model active until the replacement is ready; language changes do not reload the model.

---

## 📦 Project Structure

```text
ecoa/
├── ecoa/
│   ├── application/        # Use cases, ports, contracts, and typed settings
│   ├── domain/              # Pure text and vocabulary rules
│   ├── infrastructure/    # Audio, models, persistence, input, updates, OS adapters
│   ├── presentation/      # Classic overlay
│   ├── runtime/           # Pipeline coordinator and worker-thread lifecycle
│   ├── ui/                # Premium Focus/Docked interface
│   └── main.py            # CLI and desktop composition root
├── packaging/              # PyInstaller and Inno Setup files
├── docs/                   # Installation and technical documentation
├── tests/                  # Dictation-quality and component tests
├── run.py                  # Source entry point
├── CHANGELOG.md
└── README.md
```

---

## ⬇️ Installation

### Windows installer

Download the latest `Ecoa-Setup-x.y.z.exe` from the [Releases](https://github.com/Vinizeira/ecoa/releases/latest) page and run it. Installed copies check the same page for updates.

The current installer is unsigned, so Windows SmartScreen may display a warning. The app is installed per user and does not require administrator privileges.

### Optional NVIDIA acceleration

Ecoa can download NVIDIA cuBLAS and cuDNN DLLs only when requested. The setup downloads approximately **570 MB** of the necessary DLLs; the installer does not bundle the full CUDA runtime, and no system-wide CUDA installation is required.

Enable the optional task during installation or use the GPU setup command:

```powershell
"Ecoa.exe" --setup-gpu
"Ecoa.exe" --setup-gpu --dry-run
```

Without the acceleration files, Ecoa continues to run on the CPU.

### Run from source

Requires Windows and Python 3.10–3.12.

```powershell
python -m venv .venv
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

The first model download may require internet access. Afterward, locally installed models and dictation work without sending audio off the PC.

---

## 🧪 Tests

Run the dictation-quality suite:

```powershell
python -m pytest tests
```

The suite can also run without pytest:

```powershell
python tests\test_dictation_quality.py
```

Check Python syntax with:

```powershell
python -m compileall -q ecoa run.py tests
```

---

## 🔒 Privacy

<p align="center">
  <img src="docs/images/readme-privacy.png" alt="Ecoa local-first privacy: audio stays on your PC" width="100%">
</p>

Ecoa transcribes and stores dictation locally. Microphone audio never leaves the PC during normal transcription.

Optional AI cleanup is off by default. When enabled by the user, Ecoa sends only the final transcript text to the Claude API; audio, credentials, and API keys are not included in that text payload.

Update check: when the installed app opens, it asks `api.github.com` for the latest Ecoa release version (no account, no identifiers; turn it off in Settings › Avançado) and downloads an installer only when you click "Baixar e instalar".

---

## 📚 Documentation

- [docs/INSTALACAO.md](docs/INSTALACAO.md) — Windows installation
- [docs/TECNICO.md](docs/TECNICO.md) — technical pipeline and thread model
- [docs/UI_DESIGN.md](docs/UI_DESIGN.md) — interface design
- [CHANGELOG.md](CHANGELOG.md) — current release notes

---

## 📄 License

Ecoa is free software, licensed under the [GNU General Public License v3.0](LICENSE). You may use, study, share and modify it; distributed copies and modified versions must stay under the GPL v3 and include their source code.

Ecoa's GUI is built with [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) (GPL v3). Speech models are downloaded on demand and keep their own licenses (MIT, CC-BY-4.0, NVIDIA Open Model License and others), shown in Settings next to each model. The optional NVIDIA DLLs are downloaded from NVIDIA's own packages under NVIDIA's license.

---

## 👨‍💻 Author

Developed by **Vinizeira** — [GitHub](https://github.com/Vinizeira)
