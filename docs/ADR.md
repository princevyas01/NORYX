# Architecture Decision Record (ADR) — NORYX

## Target Machine (Verified Phase 0)
- **Device:** ASUS Zenbook 14 OLED UX3405MA (`Intel Core Ultra 5 125H`, 14 cores / 18 threads, 16 GB Micron LPDDR5x-7467, Intel Arc Graphics, Intel AI Boost NPU)
- **OS:** Windows 11 Home Single Language x64 (`10.0.26300.10248`)

## Decisions

### ADR-001: Python 3.11.14 Isolated Environment via `uv` on `E:`
- **Decision:** Provision `cpython-3.11.14-windows-x86_64` via `uv` under `e:\j2.0\NORYX\.venv` with toolchain/cache on `E:`.
- **Replaces:** Global Python 3.13 pollution or mutating `C:\` (which has only `24.88 GiB` free).
- **Reason:** Guarantees exact `cp311-win_amd64` wheel compatibility (`sherpa-onnx`, `onnxruntime`, `PySide6-Essentials`) while keeping `C:` and Python 3.13 untouched.

### ADR-002: PySide6-Essentials + Qt Quick GPU Scene Graph (`QSGGeometryNode`)
- **Decision:** Use `PySide6-Essentials==6.12.1` (omitting `PySide6_WebEngine`/`PySide6_Pdf`) with Qt Quick/QML for the Control Center and a custom `QQuickItem` (`QSGGeometryNode` + vectorized NumPy geometry updates) for the procedural golden holographic sphere HUD.
- **Replaces:** Electron, Godot, Streamlit, browser admin dashboards, and `QTimer`-driven static image rotation.
- **Reason:** Keeps idle RAM low (`< 350 MB` target), renders thousands of persistent radial particles and filament links on GPU via Qt 6 D3D11 RHI at `24-30 FPS` when visible, and suspends rendering completely when hidden.

### ADR-003: Single-Runtime CPU-First Inference Pipeline
- **Decision:**
  - Wake Word / VAD / Speaker Verification / Streaming ASR: `sherpa-onnx==2.0.4` on CPU (1 thread during standby KWS).
  - Male TTS: `kokoro-onnx==0.6.1` (`kokoro-v1.0.int8.onnx` + `voices-v1.0.bin`, default `am_michael`).
  - Optional NLU Fallback: `unsloth/Qwen3-0.6B-GGUF` (`Qwen3-0.6B-Q4_0.gguf`, non-thinking mode) loaded strictly on-demand in an isolated owned local subprocess via SHA-256-verified `llama-cpp-python==0.3.38` (`py3-none-win_amd64.whl`), never exposed to the network and unloaded when deterministic parsing suffices or memory is constrained.
- **Replaces:** Ollama, LangChain/CrewAI/AutoGen, PyTorch runtime bloat, cloud APIs, and always-resident LLMs.

### ADR-004: Strict Local-Only & Finite Action Registry Security Boundary
- **Decision:** Separate command interpretation from execution behind a central policy engine and finite action registry (`app/security/`). Outgoing emails, calls, messaging, publishing, arbitrary shell execution, and external uploads are permanently denied in policy code (not overridable by voice or LLM output).
- **Replaces:** Open-ended agent tool execution and `subprocess(..., shell=True)`.
