# Third-Party Software & Licence Notices

## Main NORYX Runtime Dependencies (`.venv`, 21 Packages)
- **PySide6-Essentials (`6.12.1`) & shiboken6 (`6.12.1`)** — `LGPL-3.0-only` (Qt for Python, dynamically linked).
- **NumPy (`2.4.6`)** — `BSD-3-Clause` (with included `0BSD`/`MIT`/`Zlib`/`CC0-1.0` subcomponents).
- **psutil (`7.2.2`)** — `BSD-3-Clause`.
- **sounddevice (`0.5.6`)** — `MIT` (PortAudio bindings; includes `cffi==2.1.1`, `pycparser==3.12`).
- **sherpa-onnx (`2.0.4`) & sherpa-onnx-core (`2.0.4`)** — `Apache-2.0`.
- **pywinauto (`0.6.9`)** — `BSD-3-Clause` (Windows UIA/Win32 GUI automation; installed in Phase 8 with `comtypes==1.5.0` `MIT`, `pywin32==312` `PSF`, `six==1.17.0` `MIT`).
- **playwright (`1.66.0`)** — `Apache-2.0` (isolated loopback-only browser context in Phase 9, reusing existing local Chromium binary; includes `greenlet==3.5.6` `MIT`/`PSF-2.0`, `pyee==16.1.0` `MIT`).
- **pytest (`9.2.0`)** — `MIT`.

## Standalone Local Subprocess Binaries & Optional Isolated Runtimes
- **llama.cpp (`b13171`, `llama-server.exe`)** — `MIT` (runs bound strictly to `127.0.0.1` on demand for `Qwen3-0.6B-Q4_0.gguf`).
- **Kyutai Pocket TTS (`v4.0.1`, `pocket-tts.exe`)** — `MIT` (standalone Rust CPU inference bound strictly to `127.0.0.1`; model weights `CC-BY-4.0`).
- **Kokoro-ONNX (`0.6.1`, optional isolated runtime outside `.venv`)** — `MIT` wrapper; `onnxruntime` (`MIT`); pulls `espeakng-loader` (`MIT` loader + `libespeak-ng` **`GPL-3.0-or-later`**) and `phonemizer` (**`GPL-3.0-or-later`**).

## Build-Time Packaging Tools Only (Isolated `.build_venv`, Excluded from `.venv` Runtime)
- **PyInstaller (`6.21.0`)** — `GPL-2.0-or-later WITH Bootloader-exception` (PyPI, freezes Windows `dist/NORYX/NORYX.exe` bundle; includes `altgraph==0.17.5` `MIT`, `pefile==2024.8.26` `MIT`, `pyinstaller-hooks-contrib==2026.11` `Apache-2.0`/`GPL-2.0`, `pywin32-ctypes==0.2.3` `BSD-3-Clause`, `setuptools==84.2.1` `MIT`).
