# Changelog

## 0.3.1 - 2026-12-27

### Changed
- **Status chip:** the docked window shows whole words, switching to a shorter one when the long one does not fit, never an ellipsis.
- **Error message:** its buttons are stacked, and a message too long for the window scrolls.

### Fixed
- **History copy:** the "Copiar" icon is visible on the focused card.
- **Errors keep the window size:** an error no longer widens or grows the docked window or cuts off the message, with or without history.
- **Keyboard focus:** the scrolling error message can be reached with Tab and shows a focus ring.
- **Side pill:** the play button no longer touches the bottom edge of the vertical pill.
- **Narrow docked window:** it stays 320 px wide once there is history; header buttons that do not fit move to the "more" menu.

## 0.3.0 - 2026-12-20

### Added
- **Springy buttons:** pressing a button sinks its lip with a spring, ghost buttons squash slightly; no hover lift, no motion from the keyboard, and reduced-motion settings are honoured.

### Changed
- **Bold echo arcs:** Eco's echo rings become three thick arcs on each side in the app colour and green.
- **Consistent button states:** every state keeps the same box, disabled buttons are flat, and dark and light themes get readable lips (light primary 3:1, light danger AA).
- **Keyboard focus:** every button shows a focus ring when reached by keyboard only; Settings navigation and About headers can be reached with Tab.
- **Bigger targets:** buttons are at least 32 px tall.
- **Clearer labels:** PT-BR button labels reworded.

### Fixed
- **History copy:** the "Copiar" button on a history card no longer disappears when pressed.
- **GPU hint:** its buttons stack instead of overflowing.
- **Settings scroll:** the scroll area is no longer an invisible Tab stop.

## 0.2.2 - 2026-12-20

### Added
- **Echolocation signature:** quiet accent-and-green echo rings sit behind Eco when ready and expand with microphone level while listening.

### Changed
- **Accessible accent fills:** custom accent colours now keep label contrast at 7:1, with theme-aware fills and edge colours.
- **Grape-tinted surfaces:** dark and light panels use a subtle purple tint to give the v3 interface a more distinctive identity.
- **Selection and focused history:** selected text uses an opaque accent with a contrasting label, and chips invert on the focused history card.

## 0.2.1 - 2026-12-20

### Added
- **Eco reacts:** blinks while idle, laughs when clicked, gets shy on hover, wears shades on GPU, celebrates every 100 dictations, shows love when you copy from history, looks surprised when listening starts and confused when nothing was heard.

## 0.2.0 - 2026-12-20

### Added
- **SRT meeting export:** export the meeting transcript as SubRip subtitles (.srt), timed from the first line.
- **Read aloud:** a shortcut, menu entry and header button read the last transcript with the Windows voice.
- **About page:** Settings shows the version, release notes and earlier releases you can reinstall.
- **Eco reactions:** nine new mascot poses (blink, celebrate, laugh, shy, cool, love, surprised, confused, wink).

### Changed
- **New look (v3):** flat design with no gradients, glow or outlines; black and graphite dark theme and a new light theme.
- **Colour by role:** green for the main action, the app colour for selection, yellow for what is live, filled status chips; every state also has a text label.
- **App colour:** pick any accent in Settings; the "Personalizado" theme folds into dark plus your colour, and the old cyan default moves to the new purple.
- **New Eco:** redrawn mascot in grape and green.
- **Faster finals on CPU:** the final pass picks its beam by device (2 on CPU, 5 on GPU) and reuses the encoder output.
- **Pause before finishing:** default silence that closes a sentence is now 1200 ms.

### Fixed
- **Header status** no longer slides under the window buttons.

## 0.1.12 - 2026-12-17

### Added
- **Natural sentence correction:** optionally repeat a corrected sentence; Ecoa replaces only a high-confidence matching span and offers Undo. Ambiguous or intentional repetitions remain separate.
- **Vocabulary suggestions:** approve a correction before saving it to the local vocabulary.
- **Writing profiles and templates:** select writing profiles and manage reusable multi-line templates locally.
- **Meeting notes:** confirm a text-only summary request or export a local TXT/Markdown transcript with timestamps and speaker labels.
- **Transcript review and performance:** low-confidence results are marked for review, with local inference time and real-time factor shown on transcript cards.
- **Pill placement menus:** choose and save the pill position from quick and context menus.

### Changed
- **Correction UX:** sentence correction uses natural repetition instead of spoken command prefixes.

## 0.1.11 - 2026-12-17

### Added
- **Meeting transcripts:** enabling Meeting mode opens the full view and keeps every transcript
  visible until Clear, without the normal history expiry.
- **Global shortcuts:** assign a single key, including punctuation, as a shortcut.

### Changed
- **Live preview:** transcript previews now update every 0.25 s by default (previously 0.4 s).

### Fixed
- **Clear history:** Clear now removes meeting transcripts from the local history database as well
  as the visible conversation.

## 0.1.10 - 2026-12-17

### Fixed
- **Language:** Portuguese dictation no longer comes out in Spanish after one sentence is
  misdetected. The previous sentence is no longer used as a hint when it is in a different
  language from the current one. This applies with the language locked and with automatic
  detection.

## 0.1.9 - 2026-12-16

### Added
- **Meeting mode:** an optional "Modo reunião" setting transcribes microphone and system audio
  together, without typing into the focused application. The overlay and history label each
  speaker as "Nome: texto", when the meeting app name is available, or as "Pessoa 1", "Pessoa 2",
  and so on.
- **Meeting history:** uncopied history entries are now removed automatically after 15 minutes.

### Fixed
- **Hotkeys:** `Ctrl+Alt+R` and the other hotkey actions now run reliably from the Windows keyboard
  hook instead of occasionally doing nothing.
- **Pill visibility:** the pill remains visible while dictating or the microphone is active, even
  when the Ecoa window is hidden, and uses a clean vertical layout on the left or right edge.

## 0.1.8 - 2026-12-16

### Changed
- **Pill placement:** the Focus pill can be placed at the top, bottom, left, or right screen edge
  (Settings -> Appearance). Side placement uses a compact vertical layout and the position is saved.
- **Longer pause before finalizing:** silence before a segment is finalized is now 3.0 s (was 0.5 s),
  so brief thinking pauses no longer split one dictation into multiple segments.

### Added
- **Spoken emoji:** saying `emoji` plus a recognized Portuguese name (for example, `emoji coração`,
  `emoji sorrindo`, `emoji foguete`) inserts the emoji character in the cleaned text.

### Fixed
- **Pill visibility:** the global show/hide shortcut can bring back a timed-out Focus pill, and the
  pill stays visible while the mouse is held over it.

## 0.1.7 - 2026-12-16

### Changed
- **Island pill:** the compact pill no longer floats on screen all the time. It appears at the
  top center when you dictate (or while the model loads), shows the text as you speak, shows
  the result for a moment and then hides. Drag either side to make it as wide as you like
  (remembered); "Restaurar tamanho padrão da pílula" in the tray menu resets it.
- **Faster:** live text updates every 0.4 s while you speak and the final text arrives sooner
  (on an RTX 4060: push-to-talk end-of-speech to final 837 → 610 ms, first partial 1.2 → 0.6 s).
  A sentence now ends after 0.5 s of silence (was 0.7 s). Automatic language detection runs while
  you speak instead of on the final.

### Fixed
- Changing a shortcut in Settings no longer "freezes": the global shortcuts pause while a new
  one is being recorded, and keys Ecoa can't use say so ("Tecla não suportada").

## 0.1.6 - 2026-12-16

### Changed
- Ecoa is now open source under the GNU GPL v3.0 (previously MIT), matching the license of its
  PyQt6 GUI toolkit.
- Design, brand and marketing working files are no longer part of the repository.
- Installers are published on the source repository's own Releases page, and the in-app updater
  now checks [Vinizeira/ecoa](https://github.com/Vinizeira/ecoa/releases/latest). The separate
  `ecoa-releases` repository is retired.
- Internal refactor into layers (domain, application, infrastructure, runtime); typed settings
  with JSON persistence and environment overrides. No change in behaviour.

### Added
- A 2-minute demo video in the README.

## 0.1.5 - 2026-12-16

### Changed
- Installers are now published to the public [ecoa-releases](https://github.com/Vinizeira/ecoa-releases/releases/latest)
  repository, so downloads and in-app updates work while the source repository stays private.
  The updater now reads releases from there.

## 0.1.4 - 2026-12-16

### Fixed
- With the device on "auto" and an NVIDIA GPU but no downloaded CUDA files, Ecoa now starts
  straight on the CPU instead of trying CUDA and showing a "GPU failed" warning on every launch.
  A single friendly card offers the NVIDIA acceleration download ("Não mostrar de novo" is
  remembered); if you explicitly chose the GPU, the message now has a button to the download.

### Added
- **Automatic update check**: when the installed app opens, Ecoa asks GitHub for the latest
  release in the background. A newer version shows "Nova versão X disponível" in the docked
  window (plus a pill toast and a tray balloon) with "Baixar e instalar", "Ver novidades",
  "Agora não" and "Pular esta versão". The installer is downloaded only on request, verified
  (sha256 digest from GitHub, or at least its size) and, after "Instalar e reiniciar", run
  silently; Ecoa closes and reopens on the new version.
- "Verificar atualizações" in the tray menu and in Settings › Avançado, with a switch to turn
  the check at startup off (on by default). Only the version is requested; nothing about the
  user, their audio or text is sent.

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
