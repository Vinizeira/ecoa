# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec for Ecoa (onedir, windowed).  Build:  pyinstaller packaging/ecoa.spec

Output: dist/Ecoa/Ecoa.exe (+ _internal/).  The Inno Setup script (ecoa.iss) packs that folder.

The NVIDIA CUDA wheels are deliberately *excluded*: cuBLAS + cuDNN are ~1 GB, so the app
downloads them on demand (ecoa/gpu_setup.py -> %LOCALAPPDATA%\\Ecoa\\cuda).
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

ROOT = Path(SPECPATH).resolve().parent                    # repo root (SPECPATH = this folder)
VERSION = (0, 1, 11, 0)
VERSION_STR = "0.1.11"

# ---------------------------------------------------------------- version resource
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=VERSION, prodvers=VERSION, mask=0x3F, flags=0x0, OS=0x40004,
                      fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[
        StringFileInfo([StringTable("040904B0", [          # en-US, Unicode
            StringStruct("CompanyName", "Vinizeira"),
            StringStruct("FileDescription", "Ecoa - transcrição de voz em tempo real"),
            StringStruct("FileVersion", VERSION_STR),
            StringStruct("InternalName", "Ecoa"),
            StringStruct("LegalCopyright", "Copyright (c) 2026 Vinizeira. GPL-3.0 License."),
            StringStruct("OriginalFilename", "Ecoa.exe"),
            StringStruct("ProductName", "Ecoa"),
            StringStruct("ProductVersion", VERSION_STR),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

# ---------------------------------------------------------------- data & binaries
datas = [
    (str(ROOT / "ecoa" / "ui" / "styles.qss"), "ecoa/ui"),
    (str(ROOT / "ecoa" / "ui" / "assets"), "ecoa/ui/assets"),          # icons/*.svg, ecoa-icon.png, README
    (str(ROOT / "ecoa" / "ui" / "assets" / "mascot"), "ecoa/ui/assets/mascot"),   # ecoa-bat-<state>.svg
]
datas += copy_metadata("keyring")                          # keyring discovers its backends through entry points
datas += collect_data_files("faster_whisper")            # assets/silero_vad_v6.onnx
datas += collect_data_files("onnxruntime")
datas += collect_data_files("_sounddevice_data")         # PortAudio DLLs

binaries = []
binaries += collect_dynamic_libs("ctranslate2")          # ctranslate2.dll, libiomp5md.dll, ...
binaries += collect_dynamic_libs("onnxruntime")
binaries += collect_dynamic_libs("_sounddevice_data")
binaries += collect_dynamic_libs("sherpa_onnx")          # sherpa_onnx/lib: _sherpa_onnx.pyd + DLLs

hiddenimports = [
    "PyQt6.QtSvg",
    "PyQt6.QtNetwork",                                   # single-instance local socket
    "webrtcvad", "_webrtcvad",
    "pynput.keyboard._win32", "pynput.mouse._win32",
    "pyperclip",
    "soundcard",
]
hiddenimports += collect_submodules("soundcard")
hiddenimports += collect_submodules("ecoa")              # lazily imported (ecoa.ui, ...)
hiddenimports += collect_submodules("sherpa_onnx")       # Parakeet / Nemotron / SenseVoice backend
hiddenimports += ["anthropic"]                           # "Limpeza com IA" (imported lazily)
hiddenimports += collect_submodules("anthropic")         # the SDK loads resource modules lazily
hiddenimports += collect_submodules("keyring.backends")  # API key in Windows Credential Manager

# Qt plugins (platforms/windows, styles, imageformats, iconengines for SVG) are collected by
# PyInstaller's PyQt6 hook once QtSvg/QtNetwork are imported.

excludes = [
    "nvidia",                    # CUDA wheels: downloaded on demand instead (see docstring)
    "tkinter", "PIL", "matplotlib", "scipy", "pandas", "IPython", "pytest",
    "PyQt6.QtWebEngineCore", "PyQt6.QtWebEngineWidgets", "PyQt6.QtQml", "PyQt6.QtQuick",
    "PyQt6.QtPdf", "PyQt6.Qt3DCore", "PyQt6.QtMultimedia", "PyQt6.QtBluetooth",
]

a = Analysis(
    [str(ROOT / "run.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Ecoa",
    icon=str(ROOT / "packaging" / "assets" / "ecoa.ico"),
    version=version_info,
    console=False,               # windowed: no terminal window
    debug=False,
    strip=False,
    upx=False,                   # UPX trips antivirus heuristics and breaks signed DLLs
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Ecoa",
)
