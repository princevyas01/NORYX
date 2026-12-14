# Model Selection & Licences (Phase 5 Verified)

Only Phase 3 (Wake Word), Phase 4 (Speaker Embedding), and Phase 5 (Silero VAD + selected primary ASR Whisper `base.en` INT8) weights are installed locally with SHA-256 verification. Phase 6–7 models (LLM, TTS) remain **uninstalled**.

| Role | Model | Upstream Source | Size | SHA-256 / Declared Licence & Notes |
| :--- | :--- | :--- | :--- | :--- |
| Wake Word (Phase 3 — Installed) | `sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` (INT8 runtime) | `k2-fsa/sherpa-onnx` (`kws-models`) | `17,626,723` B (`16.8 MiB`) | SHA-256 `f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a`; Model `README.md` metadata declares `Apache License 2.0`, trained on GigaSpeech XL. |
| Speaker Embedding (Phase 4 — Installed) | `wespeaker_en_voxceleb_resnet34_LM.onnx` | `k2-fsa/sherpa-onnx` (`speaker-recongition-models`) | `26,530,589` B (`25.3 MiB`) | SHA-256 `ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b`; Code `Apache-2.0`; VoxCeleb dataset heritage (`CC-BY-4.0` attribution). |
| VAD (Phase 5 — Installed) | `silero_vad.onnx` | `k2-fsa/sherpa-onnx` (`asr-models`) / `snakers4/silero-vad` | `643,854` B (`628.8 KiB`) | SHA-256 `9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6`; `MIT`. |
| Primary ASR (Phase 5 — Installed) | `sherpa-onnx-whisper-base.en` (`base.en-encoder/decoder.int8.onnx`) | `k2-fsa/sherpa-onnx` (`asr-models`) | `208,576,005` B archive (`160.6 MB` extracted INT8 + tokens) | SHA-256 `475bc7052ce299c007f6d5d5407ba8601f819a2867f6eecee510ed17df581542`; OpenAI Whisper weights (`MIT`); selected over Zipformer-20M after accuracy benchmark (removed Zipformer-20M cleanly). |
| Optional LLM (Phase 6) | `Qwen3-0.6B-Q4_0.gguf` | `unsloth/Qwen3-0.6B-GGUF` (official `Qwen/Qwen3-0.6B-GGUF` hosts `Q8_0` `639,446,688` B) | `382,156,480` B (`364.5 MiB`) | `Apache-2.0`. |
| Male TTS (Phase 7) | `kokoro-v1.0.int8.onnx` + `voices-v1.0.bin` | `thewh1teagle/kokoro-onnx` (`model-files-v1.1`) / `hexgrad/Kokoro-82M` | `114,119,327` B + `28,214,398` B | `Apache-2.0` (weights); runtime G2P (`espeak-ng`/`phonemizer`) uses `GPL-3.0-or-later`. |
