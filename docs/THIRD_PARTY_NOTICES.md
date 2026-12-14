# Third-Party Software & Licence Notices

## Phase 1-3 Installed Dependencies
- **PySide6-Essentials (`6.12.1`) & shiboken6 (`6.12.1`)** — `LGPL-3.0-only` (Qt for Python, dynamically linked).
- **NumPy (`2.4.6`)** — `BSD-3-Clause` (with included `0BSD`/`MIT`/`Zlib`/`CC0-1.0` subcomponents).
- **psutil (`7.2.2`)** — `BSD-3-Clause`.
- **sounddevice (`0.5.6`)** — `MIT` (PortAudio bindings; includes `cffi==2.1.1`, `pycparser==3.12`).
- **sherpa-onnx (`2.0.4`) & sherpa-onnx-core (`2.0.4`)** — `Apache-2.0`.
- **pytest (`9.2.0`)** — `MIT`.

## Planned Dependencies (Phases 4–9)
- **onnxruntime (`1.32.0`)** — `MIT`.
- **llama-cpp-python (`0.3.38`)** — `MIT` (source/SHA-256 verified before Phase 6 installation).
- **kokoro-onnx (`0.6.1`)** — `MIT` wrapper; pulls `espeakng-loader` (`MIT` wrapper + `libespeak-ng` **`GPL-3.0-or-later`**) and `phonemizer` (**`GPL-3.0-or-later`**).
- **pywinauto (`0.6.9`)** — `BSD-3-Clause`; pulls `comtypes` (`MIT`), `pywin32` (`PSF-2.0`).
- **playwright (`1.66.0`)** — `Apache-2.0`.
