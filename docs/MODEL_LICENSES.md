# Model Selection & Licences (Phases 3–7 Verified)

Installed local models verified with SHA-256 checksums (zero cloud fallback, 127.0.0.1 loopback or in-process CPU execution only):

| Role | Model | Upstream Source | Size | SHA-256 / Declared Licence & Notes |
| :--- | :--- | :--- | :--- | :--- |
| Wake Word (Phase 3) | `sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` (INT8) | `k2-fsa/sherpa-onnx` (`kws-models`) | `17,626,723` B (`16.8 MiB`) | SHA-256 `f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a`; `Apache-2.0`. |
| Speaker Embedding (Phase 4) | `wespeaker_en_voxceleb_resnet34_LM.onnx` | `k2-fsa/sherpa-onnx` (`speaker-recongition-models`) | `26,530,589` B (`25.3 MiB`) | SHA-256 `ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b`; `Apache-2.0` (VoxCeleb `CC-BY-4.0`). |
| VAD (Phase 5) | `silero_vad.onnx` | `k2-fsa/sherpa-onnx` (`asr-models`) / `snakers4/silero-vad` | `643,854` B (`628.8 KiB`) | SHA-256 `9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6`; `MIT`. |
| Primary ASR (Phase 5) | `sherpa-onnx-whisper-base.en` (`base.en-encoder/decoder.int8.onnx`) | `k2-fsa/sherpa-onnx` (`asr-models`) | `208,576,005` B archive | SHA-256 `475bc7052ce299c007f6d5d5407ba8601f819a2867f6eecee510ed17df581542`; OpenAI Whisper (`MIT`). |
| Optional Local LLM (Phase 6) | `Qwen3-0.6B-Q4_0.gguf` | `unsloth/Qwen3-0.6B-GGUF` (Hugging Face) | `382,156,480` B (`364.45 MiB`) | SHA-256 `33bcc57074ec7b6eada5a90651ee546ec0c2b271002c22baf9f1b2dd1e8f75cb`; `Apache-2.0`. Executed via `llama.cpp` `b13171` (`MIT`). |
| Primary Male TTS (Phase 7) | Kyutai Pocket TTS v4.0.1 (`english` / `model.safetensors`, `--quantize` INT8) | `kyutai-labs/pocket-tts` (`v4.0.1`) & `kyutai/pocket-tts-without-voice-cloning` | `219,029,196` B + `22,080,000` B binary | Binary `MIT`; weights `CC-BY-4.0`. Voices: `george` (`CC-BY-4.0`), `paul` (`CC-BY-4.0`), `michael` (`CC-BY-4.0`), `marius` (`CC0-1.0`). |
| Alternative Male TTS (Phase 7) | Kokoro-82M ONNX (`kokoro-v1.0.fp16.onnx` + `voices-v1.0.bin`) | `thewh1teagle/kokoro-onnx` (`model-files-v1.1`) / `hexgrad/Kokoro-82M` | `163,527,961` B + `28,214,398` B | Weights `Apache-2.0` (`bm_george`, `bm_lewis`, `am_michael`, `am_adam`, `am_fenrir`); optional isolated worker uses `phonemizer`/`espeakng-loader` (`GPL-3.0-or-later`). |
