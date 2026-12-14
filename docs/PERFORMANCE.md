# NORYX Measured Performance Log

All numbers below were measured directly on the target laptop (`ASUS Zenbook 14 OLED UX3405MA`, `Intel Core Ultra 5 125H`, `16 GB LPDDR5x`, Windows 11 x64). Private Bytes refers to **private committed memory (RAM/pagefile-backed)**; Working Set refers to **resident physical memory**; OS Available RAM is system-wide.

## Phase 1 Baseline (Desktop Shell & Procedural Holographic HUD, No Audio Stream)
Side-by-side workload: Antigravity (`3,075.8 MB` WS) + VS Code (`1,929.1 MB` WS) + Chrome (`762.3 MB` WS).

| Condition | NORYX Working Set | NORYX Private Bytes | NORYX CPU % | System Available RAM | HUD FPS |
| :--- | :---: | :---: | :---: | :---: | :---: |
| HUD Visible (`IDLE`, steady) | `226.0–226.1 MB` | `766.1 MB` | `1.93%–2.82%` | `0.90–0.94 / 15.37 GB` | `28.6–28.7 FPS` |
| HUD Hidden (`SUSPENDED`) | `236.5 MB` *(isolated run, 0.0 MB growth)* | `771.6 MB` | `0.0%–0.09%` *(steady)* | — | `0.0 FPS` (`0` ticks/paints) |

## Phase 2 (Shared WASAPI 16 kHz Audio Pipeline + Global `Ctrl+Alt+M`)
Side-by-side workload: Antigravity (`20` procs, `3,128.8 MB` RSS) + isolated Chrome (`11` procs, `656.6 MB` RSS) + isolated VS Code (`9` procs, `1,591.0 MB` RSS).

- **WASAPI Input Hardware:** `[9] Microphone Array (Intel® Smart Sound Technology for Digital Microphones)` (`48000 Hz`, `2 ch`, `Windows WASAPI`) -> `StreamingResampler` (`25`-tap windowed-sinc `48000 -> 16000 Hz` mono `float32`).
- **Pre-Allocated Ring Buffer:** `384,000` bytes (`375.0 KB` = `6.0 s` at `16000 Hz` mono `float32`); zero disk writes.
- **Stream Stability:** `0` PortAudio xruns, `0` dropped frames across active capture (`57,120` samples written in idle window), measured noise floor RMS `0.0000..0.004368` (`-47.2 dBFS` peak).

| Condition | NORYX Working Set | NORYX Private Bytes | NORYX CPU % | Audio Buffer (In-Memory) | System Available RAM | HUD FPS |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| HUD Visible (`IDLE`, WASAPI Active) | `243.6 MB` | `782.3 MB` | `3.00%` avg | `375.0 KB` fixed (`3.57 s` buffered) | `0.62 / 15.37 GB` *(Low Reserve Flagged)* | `25.9 FPS` avg (`28.6 FPS` steady) |
| HUD Visible (`MICROPHONE_OFF`, Muted) | `258.3 MB` *(post tab switch + `grabWindow`)* | `796.2 MB` | `2.50%` | `0.00 s` (`0.0` abs sum, stream closed) | `0.65 / 15.37 GB` | `23.1 FPS` *(post capture)* |

### Phase 2 Incremental Overhead vs Phase 1
- **Incremental Working Set (`IDLE`):** `+17.5 MB` (`226.1 MB` -> `243.6 MB`, well inside `< 350 MB` idle budget).
- **Incremental Audio Buffer Allocation:** Fixed `0.375 MB` (`375.0 KB`), zero dynamic growth, zeroed immediately upon mute or shutdown.
- **Shutdown Verification (Active Stream -> `shutdown()`):** `cap._stream is None`, `ring_buffer.available_samples == 0`, `NoryxAudioConsumer` thread stopped (`is_alive() == False`), Win32 `Ctrl+Alt+M` hotkey unregistered (`is_registered == False`).

## Phase 3 (Wake-Word Standby: `sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` INT8, `1` CPU Thread)
Side-by-side workload: Antigravity (`20` procs, `3,116.8 MB` RSS) + isolated Chrome (`11` procs, `656.3 MB` RSS) + isolated VS Code (`5` procs, `583.4 MB` RSS).

| Condition | NORYX Working Set | NORYX Private Bytes *(Committed)* | NORYX CPU % | Avg 30 ms KWS Frame Decode | System Available RAM | HUD FPS |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Standby `IDLE` (KWS Monitoring Active) | `295.7–295.8 MB` (`307.2 MB` standalone) | `829.2 MB` | `2.5%–3.0%` (`1.9%` standalone) | `1.33 ms` | `0.75 / 15.37 GB` | `27.2 FPS` (`28.5 FPS` standalone) |
| Post Acoustic Detection & Tab Inspection | `327.0 MB` *(post triggers + `grabWindow`)* | `860.0 MB` | `2.8%` | `1.33 ms` | `0.82 / 15.37 GB` | `26.0 FPS` |

- **KWS Calibration (`keywords_score=1.2`, `keywords_threshold=0.22`, `7` BPE spellings for `@HEY_NORYX`):**
  - **Offline SAPI Waveform Corpus (`36` utterances + `15 dB`/`10 dB` noise):** `13/14` clean positives (`92.9%` overall / `100%` natural pronunciation — only non-natural Hazel UK literal spelling miss), `13/14` at `15 dB` SNR, `0/22` false accepts across confusables, and `0` false triggers across `40+ s` continuous clean/noisy negative speech streams.
  - **Live Speaker-to-WASAPI-Microphone Trials (`Zenbook speakers -> Microphone Array`):** `3/5` positive phrases triggered (`norm_david`, `cmd_david`, `norm_zira`, `decode=11.69–14.66 ms`, `event_dispatch=11.85–14.76 ms`), while `soft_david` (`-36.6 dBFS` room speaker) and `fast_david` (`rate=2`, `-18.8 dBFS` transient speaker distortion) missed acoustically; `0/4` negative acoustic trials triggered (`neg_norah`, `neg_tricks`, `neg_vscode`, `neg_alex`) and `0` quiet-room standby false wakes occurred.

