# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for NORYX Windows x64 (--onedir with external models/ and config/)."""

import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all

ROOT = Path(r"E:\j2.0\NORYX")
VENV_SP = Path(sys.prefix) / "Lib" / "site-packages"

datas = [
    (str(ROOT / "app" / "ui"), "app/ui"),
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "app" / "audio" / "kokoro_worker.py"), "app/audio"),
]
binaries = []
hiddenimports = [
    "win32com",
    "win32com.client",
    "win32gui",
    "win32con",
    "win32api",
    "win32process",
    "win32clipboard",
    "pywintypes",
    "pythoncom",
    "comtypes",
    "pywinauto",
    "pywinauto.uia_defines",
    "pywinauto.controls.uiawrapper",
    "sounddevice",
    "cffi",
    "_cffi_backend",
    "psutil",
    "numpy",
    "playwright",
    "playwright.sync_api",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickControls2",
    "PySide6.QtWidgets",
    "PySide6.QtGui",
    "PySide6.QtCore",
    "PySide6.QtNetwork",
]

for pkg in ("sherpa_onnx", "sounddevice", "_sounddevice_data", "playwright"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# Ensure Qt Quick & Controls QML modules/plugins ship cleanly for control_center.qml & floating_hud.qml
pyside_qml = VENV_SP / "PySide6" / "qml"
for mod in ("QtQuick", "QtQml", "Qt"):
    src = pyside_qml / mod
    if src.is_dir():
        datas.append((str(src), f"PySide6/qml/{mod}"))

for dname in ("numpy.libs", "pywin32_system32"):
    dp = VENV_SP / dname
    if dp.is_dir():
        for f in dp.glob("*.dll"):
            binaries.append((str(f), dname if dname == "numpy.libs" else "."))

a = Analysis(
    [str(ROOT / "app" / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=list(dict.fromkeys(hiddenimports)),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "_tkinter",
        "unittest",
        "pytest",
        "_pytest",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtWebEngineQuick",
        "PySide6.QtPdf",
        "PySide6.QtPdfWidgets",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtMultimedia",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NORYX",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "icons" / "noryx.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="NORYX",
)
