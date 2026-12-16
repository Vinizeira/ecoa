# Changelog

## 0.1.3

### Fixed
- One-click back-to-pill button restored in the docked header.

## 0.1.2

### Improved
- NVIDIA acceleration download is smaller (about 570 MB).
- Release dependencies are hash-pinned, and GitHub Actions use pinned revisions.
- README and installation instructions have been updated.

### Fixed
- Dictation text is retained while the model loads, and only finalized text is typed.
- Model warm-up no longer blocks readiness; switching to typing resets spacing.
- Clipboard contents are restored or cleared after paste, including when a paste fails.

## 0.1.1

### Added
- **Tray-first**: `--background` / `--minimized` starts with only the tray icon; the installer's
  "Start Ecoa with Windows" task now uses it. Hiding the window never quits Ecoa.
- **Lazy model**: the model loads on first show/listen and is freed after 5/10/30 minutes idle
  (or never). Switching model keeps the current one active until the new one is ready.
- **Show/hide hotkey `Ctrl+Alt+E`** (was `Ctrl+Alt+H`; old default migrated). All hotkeys are
  editable in Settings with conflict validation and are re-registered live.
- **Docked window** can be dragged anywhere, snaps to the left/right screen edge within 24 px,
  floats otherwise, resizes from every edge and remembers its place (monitor-safe).
- **Eco, the bat mascot**, empty state with keycaps, history cards (time, language chip, copy,
  search) and a header with the mascot and status.
- **Speech models catalogue** (Whisper, Parakeet, Nemotron, SenseVoice via sherpa-onnx) with
  verified downloads; **microphone picker**, **filler-word removal**, **custom vocabulary**,
  optional **AI cleanup** (text only, off by default, key in Windows Credential Manager).
- Live typing into the focused field with correction, stopping safely if focus moves.
- NVIDIA acceleration download from Settings, with progress.
- New app icon.

### Changed
- Native Windows blur is now opt-in (Settings > Avancado or `ECOA_BACKDROP=1`); the simulated
  glass is the default and leaves no trails.
- Idle waveform is static: no animation timers while idle or hidden.
- Interface wording is "Ouvindo" everywhere; errors are shown once with a retry action.

### Fixed
- Docked window could not be moved.
- Loading status text truncated; error banner shown together with the listening state.
- Settings: combo-box arrows, shortcut feedback, NVIDIA status colour, alignment.
