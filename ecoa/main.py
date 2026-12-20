"""Ecoa desktop composition root and process entry point."""
from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication

from .infrastructure import gpu_setup
from .application.contracts import AppState, StatusEvent
from .application.settings import AppConfig, HotkeyConfig
from .infrastructure.audio import AudioStreamer
from .infrastructure.configuration import ConfigStore
from .infrastructure.paths import APP_DIR
from .presentation.overlay import OverlayGUI
from .runtime.orchestrator import MODES, Orchestrator, QtBridge

log = logging.getLogger("ecoa")

# ==================================================================== single instance
SINGLE_INSTANCE_NAME = "EcoaSingleInstance"   # also the Inno Setup AppMutex
_mutex_handle = None                          # kept alive for the process lifetime


def _acquire_single_instance_mutex() -> bool:
    """Create the named mutex. False if another Ecoa already owns it (Windows only).

    The Inno Setup installer/uninstaller watches the same name (``AppMutex``) so it
    can ask the user to close Ecoa before touching its files.
    """
    global _mutex_handle
    if sys.platform != "win32":
        return True
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    _mutex_handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_NAME)
    return ctypes.get_last_error() != 183          # ERROR_ALREADY_EXISTS


def _release_single_instance_mutex() -> None:
    """Drop the mutex early (in-app update): the installer waits for it before replacing files."""
    global _mutex_handle
    if sys.platform != "win32" or not _mutex_handle:
        return
    import ctypes
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(_mutex_handle))
    _mutex_handle = None


def _quit_for_update(app: QApplication) -> None:
    """The verified installer is running: let it replace our files, it reopens Ecoa when done."""
    _release_single_instance_mutex()
    app.quit()


def _apply_correction_candidate(orch: Orchestrator, match) -> None:
    """Apply only high-confidence matches; the transcript card exposes Undo."""
    orch.apply_correction(match)


def _notify_running_instance() -> None:
    """Ask the already-running Ecoa to show its window (best effort)."""
    sock = QLocalSocket()
    sock.connectToServer(SINGLE_INSTANCE_NAME)
    if sock.waitForConnected(1500):
        sock.write(b"show")
        sock.waitForBytesWritten(1000)
        sock.disconnectFromServer()


def _listen_for_second_launch(gui) -> QLocalServer:
    """Show/raise ``gui`` whenever a second Ecoa is launched and hands over to us."""
    QLocalServer.removeServer(SINGLE_INSTANCE_NAME)   # stale pipe from a crashed run
    server = QLocalServer()
    server.listen(SINGLE_INSTANCE_NAME)

    def _on_connection() -> None:
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.close()
        gui.setVisible(True)
        for method in ("raise_", "activateWindow"):
            getattr(gui, method, lambda: None)()

    server.newConnection.connect(_on_connection)
    return server


# ==================================================================== settings migration
def _migrate_qsettings_hotkeys(cfg: AppConfig, config_store: ConfigStore) -> None:
    """Hotkeys used to be mirrored in QSettings (premium UI). config.json is the single source
    of truth now: adopt a customised QSettings value once, then drop the stale keys."""
    try:
        from PyQt6.QtCore import QSettings
        from .ui.windows import SETTINGS_APP, SETTINGS_ORG

        s = QSettings(SETTINGS_ORG, SETTINGS_APP)
        defaults, changed = HotkeyConfig(), False
        for key in ("push_to_talk", "toggle_listen", "toggle_visibility"):
            qk = f"settings/{key}"
            if not s.contains(qk):
                continue
            val, cur = str(s.value(qk) or ""), getattr(cfg.hotkeys, key)
            old_default = key == "toggle_visibility" and val == "<ctrl>+<alt>+h"
            if val and not old_default and val != cur and cur == getattr(defaults, key):
                setattr(cfg.hotkeys, key, val)
                changed = True
            s.remove(qk)
        if changed:
            config_store.save(cfg)
            log.info("migrated hotkeys from QSettings to config.json")
    except Exception:
        log.debug("hotkey migration skipped", exc_info=True)


# ==================================================================== entry point
def _setup_logging(verbose: bool) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(threadName)-12s %(name)s: %(message)s")
    file_h = RotatingFileHandler(APP_DIR / "ecoa.log", maxBytes=2_000_000,
                                 backupCount=3, encoding="utf-8")
    file_h.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(file_h)
    if sys.stderr is not None:            # windowed (no-console) builds have no stderr
        con_h = logging.StreamHandler()
        con_h.setFormatter(fmt)
        root.addHandler(con_h)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="ecoa", description="Real-time local voice-to-text")
    p.add_argument("--model", help="speech model id (see ecoa.infrastructure.model_catalog), e.g. small, large-v3-turbo, parakeet-tdt-0.6b-v3")
    p.add_argument("--language", help="force language, e.g. pt or en (default: auto)")
    p.add_argument("--device", choices=["auto", "cpu", "cuda"])
    p.add_argument("--compute-type", help="int8 | int8_float16 | float16 | float32")
    p.add_argument("--mic", help="input device index or name substring")
    p.add_argument("--mode", choices=MODES)
    p.add_argument("--ui", choices=["premium", "classic"], default="premium",
                   help="premium = glass Focus/Docked UI (default); classic = simple overlay card")
    p.add_argument("--background", "--minimized", dest="background", action="store_true",
                   help="start hidden in the system tray (no window, no model loaded until needed)")
    p.add_argument("--setup-gpu", action="store_true",
                   help="download the NVIDIA CUDA libraries (cuBLAS/cuDNN) for GPU acceleration and exit")
    p.add_argument("--dry-run", action="store_true",
                   help="with --setup-gpu: estimate selected DLL downloads without downloading them")
    p.add_argument("--list-devices", action="store_true", help="list microphones and exit")
    p.add_argument("--save-config", action="store_true", help="write effective config and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def _purge_history(orch: Orchestrator, gui: object) -> None:
    gone = orch.store.purge_expired()
    if gone and hasattr(gui, "remove_history"):
        gui.remove_history(gone)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    _setup_logging(args.verbose)

    if args.list_devices:
        for d in AudioStreamer.list_devices():
            print(d)
        return 0

    if args.setup_gpu:                      # run by the installer; own process, own dialog
        if args.dry_run:
            for w in gpu_setup.download_cuda(dry_run=True):
                msg = (f"{w.name} {w.version}  {w.selected_size / 1e6:.0f} MB selected / "
                       f"{w.size / 1e6:.0f} MB wheel  sha256={w.sha256}  {w.url}")
                log.info("dry-run: %s", msg)
                print(msg)
            return 0
        return gpu_setup.run_gui()

    config_store = ConfigStore()
    cfg = config_store.load()
    if args.model:
        cfg.model.model_size = args.model
    if args.language:
        cfg.model.language = args.language
    if args.device:
        cfg.model.device = args.device
    if args.compute_type:
        cfg.model.compute_type = args.compute_type
    if args.mic:
        cfg.audio.device = int(args.mic) if args.mic.isdigit() else args.mic
    if args.mode:
        cfg.ui.start_mode = args.mode
    if args.save_config:
        config_store.save(cfg)
        print(f"config written to {APP_DIR / 'config.json'}")
        return 0

    app = QApplication(sys.argv)
    app.setApplicationName("Ecoa")
    app.setQuitOnLastWindowClosed(False)          # lives in the tray when hidden

    if not _acquire_single_instance_mutex():      # a second launch just surfaces the first
        log.info("Ecoa is already running; activating the existing window")
        _notify_running_instance()
        return 0

    _migrate_qsettings_hotkeys(cfg, config_store)
    orch = Orchestrator(cfg, config_writer=config_store, lazy=args.background)
    if args.ui == "premium":
        from .ui import PremiumUI            # lazy: classic mode never loads the glass UI
        gui = PremiumUI(cfg.ui, hotkeys=cfg.hotkeys, model=cfg.model, app_cfg=cfg)
        gui.requestSettings.connect(orch.apply_settings)
        gui.requestGpuReload.connect(orch.reload_model)
        gui.requestHotkeysPaused.connect(orch.hotkeys.pause)
        gui.visibilityChanged.connect(orch.on_visibility)
        gui.requestQuitForUpdate.connect(lambda: _quit_for_update(app))
    else:
        gui = OverlayGUI(cfg.ui)
    b = orch.bridge
    queued = Qt.ConnectionType.QueuedConnection   # explicit: always hop to the GUI thread
    b.transcript.connect(gui.on_transcript, queued)
    b.level.connect(gui.on_level, queued)
    b.status.connect(gui.on_state, queued)
    b.mode.connect(gui.set_mode, queued)
    b.toast.connect(lambda m, lvl: gui.toast(m, lvl), queued)
    b.correction_candidate.connect(
        lambda match: _apply_correction_candidate(orch, match), queued
    )
    if hasattr(gui, "on_correction_applied"):
        b.correction_applied.connect(gui.on_correction_applied, queued)
        b.correction_undone.connect(gui.on_correction_undone, queued)
    if hasattr(gui, "requestCorrectionUndo"):
        gui.requestCorrectionUndo.connect(orch.undo_correction)
    if hasattr(gui, "show_gpu_hint"):
        b.gpu_hint.connect(gui.show_gpu_hint, queued)
    b.toggle_visibility.connect(gui.toggle_visibility, queued)
    b.read_aloud.connect(gui.read_aloud, queued)

    gui.requestToggleListen.connect(orch.toggle_listen)
    gui.requestToggleMode.connect(orch.toggle_mode)
    gui.requestCopyLast.connect(orch.copy_last)
    if hasattr(gui, "requestMeetingSummary"):
        gui.requestMeetingSummary.connect(orch.summarize_meeting)
        orch.bridge.meeting_summary.connect(gui.show_meeting_summary, queued)
    if hasattr(gui, "requestClear"):
        gui.requestClear.connect(orch.clear_history)
    orch.store.purge_expired()                    # uncopied entries expire after 15 min
    purge_timer = QTimer(app)
    purge_timer.timeout.connect(lambda: _purge_history(orch, gui))
    purge_timer.start(60_000)
    if hasattr(gui, "requestKeepEntry"):
        gui.requestKeepEntry.connect(orch.store.keep)
    gui.requestQuit.connect(app.quit)
    app.aboutToQuit.connect(orch.shutdown)

    single_instance_server = _listen_for_second_launch(gui)   # noqa: F841 (must stay referenced)
    gui.set_mode(orch.mode)
    gui.on_state(StatusEvent(AppState.READY if args.background else AppState.LOADING,
                             "Em espera" if args.background else f"Carregando modelo {cfg.model.model_size}…",
                             model_ready=not args.background))
    if args.background and getattr(gui, "tray", None) is not None:
        log.info("started with --background: tray only, no window")
    else:
        gui.show()                                # no tray to come back from: never start invisible
    orch.start()
    start_update_check = getattr(gui, "start_update_check_soon", None)
    if start_update_check is not None:
        start_update_check()                      # background, after a delay; never blocks startup
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
