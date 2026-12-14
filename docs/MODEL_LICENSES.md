# Model Selection & Licences (Phase 0 Audit)

All model weights remain **uninstalled during Phase 1** and will be acquired only in their respective approved phases with SHA-256 verification.

| Role | Model | Upstream Source | Size | Declared Licence & Notes |
| :--- | :--- | :--- | :--- | :--- |
| Wake Word (Phase 3) | `sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` | `k2-fsa/sherpa-onnx` (`kws-models`) | `17,626,723` B (`16.8 MiB`) | Code `Apache-2.0`; trained on GigaSpeech without an explicit weights license file in the release archive (personal local use clear; commercial redistribution requires upstream review). |
| Speaker Embedding (Phase 4) | `wespeaker_en_voxceleb_resnet34_LM.onnx` | `k2-fsa/sherpa-onnx` (`speaker-recongition-models`) | `26,530,589` B (`25.3 MiB`) | Code `Apache-2.0`; VoxCeleb dataset heritage (`CC-BY-4.0` attribution required). |
| VAD (Phase 5) | `silero_vad_v5.onnx` / `silero_vad.onnx` | `snakers4/silero-vad` / `k2-fsa/sherpa-onnx` | `2,313,101` B (`2.2 MiB`) | `MIT`. |
| Streaming ASR (Phase 5) | `sherpa-onnx-streaming-zipformer-en-20M-2023-02-17` (INT8) | `k2-fsa/sherpa-onnx` (`asr-models`) | `127,887,156` B (`122.0 MiB` archive) | `Apache-2.0`. |
| Optional LLM (Phase 6) | `Qwen3-0.6B-Q4_0.gguf` | `unsloth/Qwen3-0.6B-GGUF` (official `Qwen/Qwen3-0.6B-GGUF` hosts `Q8_0` `639,446,688` B) | `382,156,480` B (`364.5 MiB`) | `Apache-2.0`. |
| Male TTS (Phase 7) | `kokoro-v1.0.int8.onnx` + `voices-v1.0.bin` | `thewh1teagle/kokoro-onnx` (`model-files-v1.1`) / `hexgrad/Kokoro-82M` | `114,119,327` B + `28,214,398` B | `Apache-2.0` (weights); runtime G2P (`espeak-ng`/`phonemizer`) uses `GPL-3.0-or-later`. |
