"""Live local TTS synthesis & WASAPI playback manager (Pocket TTS + Kokoro-82M)."""

from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional
import urllib.parse
import urllib.request
import zipfile

import numpy as np
import psutil
from PySide6.QtCore import QObject, Signal
import sounddevice as sd

from app.audio.tts_audition import OutputEndpointSpec, resolve_wasapi_output
from app.audio.voice_dsp import apply_clarity_chain, resample_for_wasapi, time_stretch_preserve_pitch
from app.core.configuration import is_loopback_url
from app.llm.qwen_engine import sanitize_spoken_response
from app.security.network_guard import open_loopback_request


SAMPLE_PREVIEW_SENTENCE = "Good morning. All local systems are ready for your command."

_SENTENCE_SPLIT_RE = re.compile(r"(?<!\d)(?<!\be\.g)(?<!\bi\.e)(?<!\bvs)(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<=[\.\!\?])\s+")


def normalize_for_speech(text: str) -> str:
    """Normalize arbitrary LLM or system output into natural speakable plain English."""
    clean = sanitize_spoken_response(text)
    if not clean:
        return ""
    clean = clean.replace("%", " percent")
    clean = re.sub(r"\s*&\s*", " and ", clean)
    clean = re.sub(r"[\"\u201c\u201d\(\)\[\]\{\}]", "", clean)
    clean = re.sub(r"\s+([,\.\!\?;:])", r"\1", clean)
    clean = re.sub(r"\s{2,}", " ", clean).strip()
    return clean


def split_speech_sentences(text: str) -> List[str]:
    """Split normalized speech cleanly on sentence boundaries and long clauses for fast first-audio."""
    norm = normalize_for_speech(text)
    if not norm:
        return []
    raw_parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(norm) if p.strip()]
    parts: List[str] = []
    for rp in raw_parts or [norm]:
        if len(rp) > 75 and (", " in rp or "; " in rp):
            clauses = re.split(r"(?<=[,;])\s+", rp)
            buf = ""
            for cl in clauses:
                cl = cl.strip()
                if not cl:
                    continue
                if buf and len(buf) + 1 + len(cl) < 48:
                    buf = f"{buf} {cl}"
                elif buf and len(buf) >= 24:
                    parts.append(buf)
                    buf = cl
                else:
                    buf = f"{buf} {cl}".strip() if buf else cl
            if buf:
                parts.append(buf)
        else:
            parts.append(rp)
    merged: List[str] = []
    for part in parts:
        if merged and len(merged[-1]) < 42 and (len(merged[-1]) + len(part) + 1) <= 180:
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


@dataclass(frozen=True)
class VoiceCandidate:
    """Metadata for an evaluated locally available male TTS voice."""

    key: str
    engine_id: str
    voice_id: str
    display_name: str
    engine_label: str
    lang: str
    accent: str
    license: str


POCKET_VOICE_DEFS = (
    ("george", "Kyutai Pocket TTS (INT8) — George", "en-us", "Crisp medium-register male (VCTK p315)", "CC-BY-4.0"),
    ("paul", "Kyutai Pocket TTS (INT8) — Paul", "en-us", "Warm conversational male (VCTK p259)", "CC-BY-4.0"),
    ("michael", "Kyutai Pocket TTS (INT8) — Michael", "en-us", "Deep calm baritone male (VCTK p360)", "CC-BY-4.0"),
    ("marius", "Kyutai Pocket TTS (INT8) — Marius", "en-us", "Soft-spoken male (Voice Donation)", "CC0-1.0"),
)

KOKORO_VOICE_DEFS = (
    ("bm_george", "Kokoro-82M (FP16) — BM George", "en-gb", "Clear British male (Kokoro)", "Apache-2.0 (+GPL-3.0 G2P)"),
    ("bm_lewis", "Kokoro-82M (FP16) — BM Lewis", "en-gb", "Composed British baritone (Kokoro)", "Apache-2.0 (+GPL-3.0 G2P)"),
    ("am_michael", "Kokoro-82M (FP16) — AM Michael", "en-us", "Calm American male (Kokoro)", "Apache-2.0 (+GPL-3.0 G2P)"),
    ("am_adam", "Kokoro-82M (FP16) — AM Adam", "en-us", "Neutral American male (Kokoro)", "Apache-2.0 (+GPL-3.0 G2P)"),
    ("am_fenrir", "Kokoro-82M (FP16) — AM Fenrir", "en-us", "Brisk medium-high American male (Kokoro)", "Apache-2.0 (+GPL-3.0 G2P)"),
)


def _find_kokoro_worker_script(project_root: Path) -> Optional[Path]:
    from app.core.paths import get_resource_root

    base = project_root.resolve()
    candidates = [
        get_resource_root() / "app" / "audio" / "kokoro_worker.py",
        base / "app" / "audio" / "kokoro_worker.py",
        Path(__file__).resolve().parent / "kokoro_worker.py",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _find_kokoro_runtime_python(project_root: Path) -> Optional[Path]:
    from app.core.paths import get_resource_root

    base = project_root.resolve()
    res_parent = get_resource_root().resolve().parent
    candidates = [
        base / "runtime" / "kokoro" / "noryx-kokoro-worker.exe",
        base / "runtime" / "kokoro" / "python.exe",
        res_parent / "runtime" / "kokoro" / "noryx-kokoro-worker.exe",
        res_parent / "runtime" / "kokoro" / "python.exe",
        base / "models" / "tts" / "kokoro_venv" / "Scripts" / "python.exe",
        base.parent / "tts_eval" / "kokoro_venv" / "Scripts" / "python.exe",
        base.parent.parent.parent / "tts_eval" / "kokoro_venv" / "Scripts" / "python.exe",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def discover_available_voices(project_root: Path) -> List[VoiceCandidate]:
    """Return ONLY evaluated male voices whose runtime & weights genuinely exist on disk."""
    found: List[VoiceCandidate] = []
    pocket_dir = project_root / "models" / "tts" / "pocket-tts"
    if (
        (pocket_dir / "pocket-tts.exe").is_file()
        and (pocket_dir / "model.safetensors").is_file()
        and (pocket_dir / "tokenizer.json").is_file()
        and (pocket_dir / "english_local.yaml").is_file()
    ):
        for vid, disp, lang, accent, lic in POCKET_VOICE_DEFS:
            if (pocket_dir / "voices" / f"{vid}.safetensors").is_file():
                found.append(
                    VoiceCandidate(
                        key=f"pocket:{vid}",
                        engine_id="pocket",
                        voice_id=vid,
                        display_name=disp,
                        engine_label="Kyutai Pocket TTS v4.0.1 (INT8 Rust)",
                        lang=lang,
                        accent=accent,
                        license=lic,
                    )
                )

    kokoro_dir = project_root / "models" / "tts" / "kokoro-onnx"
    kok_model = kokoro_dir / "kokoro-v1.0.fp16.onnx"
    kok_voices = kokoro_dir / "voices-v1.0.bin"
    kok_py = _find_kokoro_runtime_python(project_root)
    kok_worker = _find_kokoro_worker_script(project_root)
    if kok_model.is_file() and kok_voices.is_file() and kok_py is not None and kok_worker is not None:
        try:
            with zipfile.ZipFile(kok_voices, "r") as zf:
                entries = set(zf.namelist())
        except Exception:
            entries = set()
        for vid, disp, lang, accent, lic in KOKORO_VOICE_DEFS:
            if f"{vid}.npy" in entries:
                found.append(
                    VoiceCandidate(
                        key=f"kokoro:{vid}",
                        engine_id="kokoro",
                        voice_id=vid,
                        display_name=disp,
                        engine_label="Kokoro-82M ONNX (FP16)",
                        lang=lang,
                        accent=accent,
                        license=lic,
                    )
                )
    return found


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _set_below_normal(pid: int) -> None:
    try:
        psutil.Process(pid).nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass


def _process_tree_rss_mb(pid: int) -> float:
    """Measure combined resident set size (MB) of a worker process and its children (e.g. Windows venv launcher -> python.exe)."""
    try:
        proc = psutil.Process(pid)
        total = proc.memory_info().rss
        for child in proc.children(recursive=True):
            try:
                total += child.memory_info().rss
            except Exception:
                pass
        return round(total / (1024.0 * 1024.0), 1)
    except Exception:
        return 0.0


def _terminate_process_tree(proc: subprocess.Popen[Any]) -> None:
    """Cleanly stop a subprocess along with any child processes spawned by a Windows venv wrapper."""
    try:
        children = psutil.Process(proc.pid).children(recursive=True)
    except Exception:
        children = []
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
    except Exception:
        pass
    for child in children:
        try:
            if child.is_running():
                child.terminate()
        except Exception:
            pass
    if children:
        _, alive = psutil.wait_procs(children, timeout=1.5)
        for child in alive:
            try:
                child.kill()
            except Exception:
                pass


class _PocketBackend:
    """Single loaded instance of standalone pocket-tts.exe bound strictly to 127.0.0.1."""

    def __init__(self, pocket_dir: Path, voice_id: str) -> None:
        self._dir = pocket_dir
        self._voice_id = voice_id
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._port = 0
        self._lock = threading.RLock()
        self.last_load_ms = 0.0

    @property
    def voice_id(self) -> str:
        return self._voice_id

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def memory_mb(self) -> float:
        if self._proc is None or self._proc.poll() is not None:
            return 0.0
        return _process_tree_rss_mb(self._proc.pid)

    def ensure_started(self, voice_id: str) -> bool:
        with self._lock:
            if self.is_running and self._voice_id == voice_id:
                return True
            self.stop()
            self._voice_id = voice_id
            port = _free_loopback_port()
            health_url = f"http://127.0.0.1:{port}/health"
            if not is_loopback_url(health_url):
                return False
            env = dict(os.environ)
            env["RAYON_NUM_THREADS"] = "2"
            cmd = [
                str(self._dir / "pocket-tts.exe"),
                "serve",
                "--host", "127.0.0.1",
                "--port", str(port),
                "--config", str(self._dir / "english_local.yaml"),
                "--default-voice", str(self._dir / "voices" / f"{voice_id}.safetensors"),
                "--quantize",
            ]
            t0 = time.perf_counter()
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            _set_below_normal(proc.pid)
            self._proc = proc
            self._port = port
            deadline = time.perf_counter() + 25.0
            while time.perf_counter() < deadline:
                if proc.poll() is not None:
                    self.stop()
                    return False
                try:
                    with open_loopback_request(health_url, timeout=1.0) as r:
                        if r.status == 200:
                            self.last_load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                            return True
                except Exception:
                    time.sleep(0.06)
            self.stop()
            return False

    def synthesize(self, text: str, speed: float) -> tuple[np.ndarray, int, float, float]:
        with self._lock:
            if not self.is_running:
                raise RuntimeError("Pocket TTS backend not started")
            url = f"http://127.0.0.1:{self._port}/tts"
            if not is_loopback_url(url):
                raise RuntimeError("Blocked non-loopback TTS URL")
            body = urllib.parse.urlencode({"text": text}).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            t0 = time.perf_counter()
            ttfa_ms: Optional[float] = None
            chunks: List[bytes] = []
            with open_loopback_request(req, timeout=45.0) as resp:
                hdr = resp.read(44)
                if hdr:
                    chunks.append(hdr)
                while True:
                    b = resp.read(2048)
                    if not b:
                        break
                    if ttfa_ms is None:
                        ttfa_ms = (time.perf_counter() - t0) * 1000.0
                    chunks.append(b)
            total_ms = (time.perf_counter() - t0) * 1000.0
            raw_bytes = b"".join(chunks)
            data_idx = raw_bytes.find(b"data")
            pcm_bytes = raw_bytes[data_idx + 8 :] if data_idx != -1 else raw_bytes[44:]
            pcm_bytes = pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)]
            arr = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32) / 32768.0
            if abs(speed - 1.0) > 0.025:
                arr = time_stretch_preserve_pitch(arr, 24000, speed)
            return arr, 24000, round(ttfa_ms if ttfa_ms is not None else total_ms, 1), round(total_ms, 1)

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._port = 0
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            except Exception:
                pass


class _KokoroBackend:
    """Single loaded Kokoro-82M ONNX FP16 worker subprocess over private stdio JSON."""

    def __init__(self, python_exe: Path, worker_script: Path, model_path: Path, voices_path: Path) -> None:
        self._py = python_exe
        self._script = worker_script
        self._model = model_path
        self._voices = voices_path
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.RLock()
        self.last_load_ms = 0.0

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def memory_mb(self) -> float:
        if self._proc is None or self._proc.poll() is not None:
            return 0.0
        return _process_tree_rss_mb(self._proc.pid)

    def ensure_started(self) -> bool:
        with self._lock:
            if self.is_running:
                return True
            t0 = time.perf_counter()
            proc = subprocess.Popen(
                [
                    str(self._py),
                    "-E",
                    "-s",
                    "-u",
                    str(self._script),
                    "--model", str(self._model),
                    "--voices", str(self._voices),
                    "--threads", "4",
                    "--warmup",
                ],
                cwd=str(self._py.parent),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            _set_below_normal(proc.pid)
            self._proc = proc
            ready_line = proc.stdout.readline() if proc.stdout else ""
            if not ready_line:
                self.stop()
                return False
            info = json.loads(ready_line)
            self.last_load_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            return bool(info.get("event") == "ready")

    def synthesize(self, text: str, voice_id: str, lang: str, speed: float) -> tuple[np.ndarray, int, float, float]:
        with self._lock:
            if not self.ensure_started() or self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
                raise RuntimeError("Kokoro worker failed to start")
            t0 = time.perf_counter()
            self._proc.stdin.write(json.dumps({"text": text, "voice": voice_id, "lang": lang, "speed": speed}) + "\n")
            self._proc.stdin.flush()
            resp_line = self._proc.stdout.readline()
            total_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            if not resp_line:
                self.stop()
                raise RuntimeError("Kokoro worker terminated unexpectedly")
            resp = json.loads(resp_line)
            if not resp.get("ok"):
                raise RuntimeError(str(resp.get("error", "Kokoro synthesis failed")))
            raw = base64.b64decode(resp["pcm_f32_b64"])
            arr = np.frombuffer(raw, dtype="<f4").copy()
            sr = int(resp.get("sample_rate", 24000))
            return arr, sr, total_ms, total_ms

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin:
                    try:
                        proc.stdin.write('{"cmd":"quit"}\n')
                        proc.stdin.flush()
                    except Exception:
                        pass
            except Exception:
                pass
            _terminate_process_tree(proc)


class SpeechOutputManager(QObject):
    """Single-model local TTS worker with persistent voice selection, sentence streaming, Pause/Resume/Stop."""

    voicesChanged = Signal()
    settingsChanged = Signal()
    speechStateChanged = Signal(str, str)  # state: idle|speaking|paused, detail
    amplitudeChanged = Signal(float)
    speechError = Signal(str)
    metricsMeasured = Signal(float, float)  # ttfa_ms, total_synth_ms

    def __init__(
        self,
        project_root: Path,
        settings_path: Path,
        parent: Optional[QObject] = None,
        *,
        safety_reserve_mb: int = 3072,
        idle_unload_seconds: int = 90,
        avail_memory_mb_fn: Optional[Callable[[], float]] = None,
        allow_commit_headroom_fn: Optional[Callable[[], bool]] = None,
        stream_factory: Optional[Callable[[OutputEndpointSpec], Any]] = None,
    ) -> None:
        super().__init__(parent)
        self._root = project_root
        self._settings_path = settings_path
        self._reserve_mb = int(safety_reserve_mb)
        self._idle_unload_seconds = max(15, int(idle_unload_seconds))
        self._last_used_mono = 0.0
        self._avail_mb_fn = avail_memory_mb_fn or (lambda: psutil.virtual_memory().available / (1024.0 * 1024.0))
        self._allow_commit_fn = allow_commit_headroom_fn
        self._stream_factory = stream_factory

        self._voices: List[VoiceCandidate] = discover_available_voices(project_root)
        self._voice_map: Dict[str, VoiceCandidate] = {v.key: v for v in self._voices}

        # Default strictly preserves approved initial voice (`pocket:george`) when present
        self._selected_voice_key = "pocket:george" if "pocket:george" in self._voice_map else (self._voices[0].key if self._voices else "")
        self._speed = 1.0
        self._volume = 1.0
        self._auto_speak = True
        self._clarity_enabled = True
        self._load_settings()

        self._pocket: Optional[_PocketBackend] = None
        self._kokoro: Optional[_KokoroBackend] = None
        self._active_engine_kind: Optional[str] = None
        self._ack_cache: "OrderedDict[tuple[str, float, str], tuple[np.ndarray, int]]" = OrderedDict()

        self._lock = threading.RLock()
        self._speech_seq = 0
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._shutting_down = False
        self._warmup_thread: Optional[threading.Thread] = None
        self._worker_thread: Optional[threading.Thread] = None
        self._active_stream: Any = None
        self._playback_state = "idle"  # idle | speaking | paused
        self._active_detail = "Ready"
        self._last_ttfa_ms = 0.0
        self._last_synth_ms = 0.0
        self._endpoint_summary = self._probe_endpoint()

    @staticmethod
    def _probe_endpoint() -> str:
        try:
            ep = resolve_wasapi_output(24000)
            return f"{ep.hostapi_name}: {ep.device_name} · {ep.sample_rate} Hz · {ep.channels} ch"
        except Exception as exc:
            return f"System default output ({exc})"

    def _load_settings(self) -> None:
        if not self._settings_path.is_file():
            return
        try:
            data = json.loads(self._settings_path.read_text(encoding="utf-8-sig"))
        except Exception:
            return
        saved_key = str(data.get("selected_voice_key", ""))
        if saved_key and saved_key in self._voice_map:
            self._selected_voice_key = saved_key
        if "speed" in data:
            self._speed = float(min(1.35, max(0.75, float(data["speed"]))))
        if "volume" in data:
            self._volume = float(min(1.0, max(0.10, float(data["volume"]))))
        if "auto_speak" in data:
            self._auto_speak = bool(data["auto_speak"])
        if "clarity_enabled" in data:
            self._clarity_enabled = bool(data["clarity_enabled"])

    def _save_settings(self) -> None:
        self._settings_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "selected_voice_key": self._selected_voice_key,
            "speed": round(self._speed, 2),
            "volume": round(self._volume, 2),
            "auto_speak": self._auto_speak,
            "clarity_enabled": self._clarity_enabled,
        }
        tmp = self._settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self._settings_path)

    @property
    def available_voices(self) -> List[VoiceCandidate]:
        return list(self._voices)

    @property
    def selected_voice_key(self) -> str:
        return self._selected_voice_key

    @property
    def selected_voice(self) -> Optional[VoiceCandidate]:
        return self._voice_map.get(self._selected_voice_key)

    @property
    def speed(self) -> float:
        return self._speed

    @property
    def volume(self) -> float:
        return self._volume

    @property
    def auto_speak(self) -> bool:
        return self._auto_speak

    @property
    def clarity_enabled(self) -> bool:
        return self._clarity_enabled

    @property
    def playback_state(self) -> str:
        with self._lock:
            return self._playback_state

    @property
    def is_speaking(self) -> bool:
        with self._lock:
            return self._playback_state in {"speaking", "paused"}

    @property
    def endpoint_summary(self) -> str:
        return self._endpoint_summary

    @property
    def loaded_engine_label(self) -> str:
        if self._pocket is not None and self._pocket.is_running:
            return f"Pocket TTS ({self._pocket.voice_id})"
        if self._kokoro is not None and self._kokoro.is_running:
            return "Kokoro-82M ONNX"
        return "Unloaded (on-demand)"

    @property
    def backend_memory_mb(self) -> float:
        if self._pocket is not None and self._pocket.is_running:
            return self._pocket.memory_mb
        if self._kokoro is not None and self._kokoro.is_running:
            return self._kokoro.memory_mb
        return 0.0

    @property
    def last_ttfa_ms(self) -> float:
        return self._last_ttfa_ms

    @property
    def last_synth_ms(self) -> float:
        return self._last_synth_ms

    def select_voice(self, voice_key: str) -> bool:
        if voice_key not in self._voice_map:
            return False
        if self._selected_voice_key == voice_key:
            return True
        self.stop_speaking()
        self._selected_voice_key = voice_key
        self._save_settings()
        # Switch running backend cleanly right away without restarting NORYX if loaded
        cand = self._voice_map[voice_key]
        if self._active_engine_kind is not None:
            if cand.engine_id != self._active_engine_kind:
                self._unload_backends()
            elif cand.engine_id == "pocket" and self._pocket is not None and self._pocket.is_running:
                threading.Thread(target=lambda: self._ensure_backend(cand), daemon=True).start()
        self.settingsChanged.emit()
        return True

    def set_speed(self, value: float) -> None:
        self._speed = float(min(1.35, max(0.75, float(value))))
        self._save_settings()
        self.settingsChanged.emit()

    def set_volume(self, value: float) -> None:
        self._volume = float(min(1.0, max(0.10, float(value))))
        self._save_settings()
        self.settingsChanged.emit()

    def set_auto_speak(self, enabled: bool) -> None:
        self._auto_speak = bool(enabled)
        self._save_settings()
        self.settingsChanged.emit()

    def set_clarity_enabled(self, enabled: bool) -> None:
        self._clarity_enabled = bool(enabled)
        self._save_settings()
        self.settingsChanged.emit()

    def _unload_backends(self) -> None:
        if self._pocket is not None:
            self._pocket.stop()
        if self._kokoro is not None:
            self._kokoro.stop()
        self._active_engine_kind = None

    def maybe_unload_if_idle(self, avail_memory_mb: Optional[float] = None) -> bool:
        """Stop idle TTS worker subprocesses while preserving in-memory short ack cache."""
        with self._lock:
            if self._playback_state in {"speaking", "paused"}:
                return False
            has_running = (
                (self._pocket is not None and self._pocket.is_running)
                or (self._kokoro is not None and self._kokoro.is_running)
            )
            if not has_running:
                return False
            idle_s = time.monotonic() - self._last_used_mono
        if idle_s >= float(self._idle_unload_seconds) or (
            avail_memory_mb is not None
            and float(avail_memory_mb) < float(self._reserve_mb) * 0.85
            and not (self._allow_commit_fn is not None and self._allow_commit_fn())
        ):
            self._unload_backends()
            self.settingsChanged.emit()
            return True
        return False

    def _ensure_backend(self, cand: VoiceCandidate) -> tuple[bool, str]:
        if cand.engine_id == "pocket":
            if self._kokoro is not None and self._kokoro.is_running:
                self._kokoro.stop()
            if self._pocket is None:
                self._pocket = _PocketBackend(self._root / "models" / "tts" / "pocket-tts", cand.voice_id)
            if not self._pocket.is_running or self._pocket.voice_id != cand.voice_id:
                avail = float(self._avail_mb_fn())
                commit_ok = bool(self._allow_commit_fn is not None and self._allow_commit_fn())
                if not self._pocket.is_running and avail < float(self._reserve_mb) and not commit_ok:
                    return False, f"Available RAM ({avail:.0f} MB) is below the {self._reserve_mb} MB reserve"
                if not self._pocket.ensure_started(cand.voice_id):
                    return False, "Failed to start Pocket TTS worker"
            self._active_engine_kind = "pocket"
            self._last_used_mono = time.monotonic()
            return True, ""

        if self._pocket is not None and self._pocket.is_running:
            self._pocket.stop()
        if self._kokoro is None:
            py = _find_kokoro_runtime_python(self._root)
            worker_script = _find_kokoro_worker_script(self._root)
            if py is None or worker_script is None:
                return False, "Kokoro runtime missing"
            self._kokoro = _KokoroBackend(
                py,
                worker_script,
                self._root / "models" / "tts" / "kokoro-onnx" / "kokoro-v1.0.fp16.onnx",
                self._root / "models" / "tts" / "kokoro-onnx" / "voices-v1.0.bin",
            )
        if not self._kokoro.is_running:
            avail = float(self._avail_mb_fn())
            commit_ok = bool(self._allow_commit_fn is not None and self._allow_commit_fn())
            if avail < float(self._reserve_mb) and not commit_ok:
                return False, f"Available RAM ({avail:.0f} MB) is below the {self._reserve_mb} MB reserve"
            if not self._kokoro.ensure_started():
                return False, "Failed to start Kokoro worker"
        self._active_engine_kind = "kokoro"
        self._last_used_mono = time.monotonic()
        return True, ""

    def preload_selected_async(self) -> None:
        """Warm the active local TTS engine in the background so first speech responds quickly."""
        if self._shutting_down:
            return
        cand = self.selected_voice
        if cand is None:
            return

        def _warm() -> None:
            try:
                if self._shutting_down:
                    return
                with self._lock:
                    if not self._shutting_down:
                        self._ensure_backend(cand)
            except Exception:
                pass

        t = threading.Thread(target=_warm, daemon=True, name="noryx-tts-warmup")
        self._warmup_thread = t
        t.start()

    def _synthesize_sentence(self, cand: VoiceCandidate, sentence: str, speed: float) -> tuple[np.ndarray, int, float, float]:
        cache_key = (cand.key, round(speed, 2), sentence)
        if len(sentence) <= 55 and cache_key in self._ack_cache:
            arr, sr = self._ack_cache[cache_key]
            self._ack_cache.move_to_end(cache_key)
            return arr.copy(), sr, 1.0, 1.0

        ok, err = self._ensure_backend(cand)
        if not ok:
            raise RuntimeError(err)

        if cand.engine_id == "pocket":
            assert self._pocket is not None
            arr, sr, ttfa, total = self._pocket.synthesize(sentence, speed)
        else:
            assert self._kokoro is not None
            arr, sr, ttfa, total = self._kokoro.synthesize(sentence, cand.voice_id, cand.lang, speed)

        if len(sentence) <= 55:
            self._ack_cache[cache_key] = (arr.copy(), sr)
            if len(self._ack_cache) > 24:
                self._ack_cache.popitem(last=False)
        return arr, sr, ttfa, total

    def speak_text(self, text: str, *, force: bool = False) -> bool:
        """Speak normalized text sentence-by-sentence with selected local voice & controls."""
        cand = self.selected_voice
        if cand is None:
            self.speechError.emit("No locally verified TTS voice is available.")
            return False
        if not force and not self._auto_speak:
            return False
        sentences = split_speech_sentences(text)
        if not sentences:
            return False

        self.stop_speaking(_emit_idle=False)
        stop_ev = threading.Event()
        self._pause_event.set()
        self._endpoint_summary = self._probe_endpoint()
        with self._lock:
            self._speech_seq += 1
            speech_id = self._speech_seq
            self._stop_event = stop_ev
            self._playback_state = "speaking"
            self._active_detail = f"{cand.display_name} ({len(sentences)} sentence{'s' if len(sentences) != 1 else ''})"
        self.speechStateChanged.emit("speaking", self._active_detail)

        t = threading.Thread(
            target=self._run_speech_pipeline,
            args=(cand, sentences, self._speed, self._clarity_enabled, speech_id, stop_ev),
            name="noryx-live-tts",
            daemon=True,
        )
        with self._lock:
            self._worker_thread = t
        t.start()
        return True

    def play_sample(self, text: str = SAMPLE_PREVIEW_SENTENCE) -> bool:
        """Play a sample using the live selected voice regardless of Auto-Speak toggle."""
        return self.speak_text(text, force=True)

    def pause_speaking(self) -> None:
        with self._lock:
            if self._playback_state != "speaking":
                return
            self._playback_state = "paused"
            self._pause_event.clear()
        self.amplitudeChanged.emit(0.0)
        self.speechStateChanged.emit("paused", "Speech paused")

    def resume_speaking(self) -> None:
        with self._lock:
            if self._playback_state != "paused":
                return
            self._playback_state = "speaking"
            self._pause_event.set()
        self.speechStateChanged.emit("speaking", self._active_detail)

    def stop_speaking(self, *, _emit_idle: bool = True) -> None:
        """Immediately halt playback and cancel all remaining queued sentences."""
        with self._lock:
            self._speech_seq += 1
            seq_at_stop = self._speech_seq
            self._stop_event.set()
            self._pause_event.set()
            t = self._worker_thread
            st = self._active_stream
        if st is not None:
            try:
                st.abort()
            except Exception:
                try:
                    st.stop()
                except Exception:
                    pass
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)
        with self._lock:
            is_latest = (self._speech_seq == seq_at_stop)
            if is_latest:
                self._playback_state = "idle"
                self._active_detail = "Ready"
        if is_latest and not self._shutting_down:
            self.amplitudeChanged.emit(0.0)
            if _emit_idle:
                self.speechStateChanged.emit("idle", "Ready")

    def shutdown(self) -> None:
        self._shutting_down = True
        self.stop_speaking(_emit_idle=False)
        wt = self._warmup_thread
        if wt is not None and wt.is_alive() and wt is not threading.current_thread():
            wt.join(timeout=1.5)
        self._unload_backends()

    def _open_stream(self, ep: OutputEndpointSpec) -> Any:
        if self._stream_factory is not None:
            return self._stream_factory(ep)
        return sd.OutputStream(
            device=ep.device_index,
            samplerate=ep.sample_rate,
            channels=ep.channels,
            dtype="float32",
            blocksize=1024,
        )

    def _prepare_frames(self, mono: np.ndarray, src_rate: int, ep: OutputEndpointSpec, clarity: bool) -> np.ndarray:
        sig = apply_clarity_chain(mono, src_rate) if clarity else mono
        up = resample_for_wasapi(sig, src_rate, ep.sample_rate)
        scaled = np.clip(up * self._volume, -1.0, 1.0).astype(np.float32, copy=False)
        if ep.channels == 2:
            return np.column_stack((scaled, scaled)).astype(np.float32, copy=False)
        return scaled.reshape(-1, 1)

    def _run_speech_pipeline(
        self,
        cand: VoiceCandidate,
        sentences: List[str],
        speed: float,
        clarity: bool,
        speech_id: int = 0,
        stop_ev: Optional[threading.Event] = None,
    ) -> None:
        ev = stop_ev or self._stop_event
        ep = (
            resolve_wasapi_output(24000)
            if self._stream_factory is None
            else OutputEndpointSpec(None, "Mock WASAPI", "WASAPI", 48000, 2)
        )
        pcm_q: "queue.Queue[Optional[tuple[np.ndarray, int, float, float]]]" = queue.Queue(maxsize=3)
        synth_err: List[str] = []

        def _producer() -> None:
            try:
                for sent in sentences:
                    if ev.is_set():
                        break
                    arr, sr, ttfa, tot = self._synthesize_sentence(cand, sent, speed)
                    if ev.is_set():
                        break
                    while not ev.is_set():
                        try:
                            pcm_q.put((arr, sr, ttfa, tot), timeout=0.05)
                            break
                        except queue.Full:
                            continue
            except Exception as exc:
                synth_err.append(str(exc))
            finally:
                while True:
                    try:
                        pcm_q.put(None, timeout=0.05)
                        break
                    except queue.Full:
                        if ev.is_set():
                            break

        prod = threading.Thread(target=_producer, name="noryx-tts-synth", daemon=True)
        prod.start()

        first_ttfa: Optional[float] = None
        total_synth_ms = 0.0
        idx = 0
        try:
            stream = self._open_stream(ep)
            stream.start()
            with self._lock:
                self._active_stream = stream
            try:
                while not ev.is_set():
                    try:
                        item = pcm_q.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if item is None:
                        break
                    arr, sr, ttfa, tot = item
                    if first_ttfa is None:
                        first_ttfa = ttfa
                    total_synth_ms += tot
                    start_vol = max(0.05, self._volume)
                    frames = self._prepare_frames(arr, sr, ep, clarity)
                    block = 1024 if ep.sample_rate >= 44100 else 512
                    pos = 0
                    total = frames.shape[0]
                    while pos < total and not ev.is_set():
                        if not self._pause_event.is_set():
                            self.amplitudeChanged.emit(0.0)
                            while not self._pause_event.is_set() and not ev.is_set():
                                time.sleep(0.03)
                            if ev.is_set():
                                break
                        chunk = frames[pos : pos + block]
                        pos += chunk.shape[0]
                        vol_scale = float(self._volume) / start_vol
                        live_chunk = chunk if abs(vol_scale - 1.0) < 0.01 else np.clip(chunk * vol_scale, -1.0, 1.0)
                        rms = float(np.sqrt(np.mean(np.square(live_chunk)))) if live_chunk.size else 0.0
                        self.amplitudeChanged.emit(float(min(1.0, max(0.0, rms * 3.4))))
                        stream.write(live_chunk)
                    idx += 1
                    # Brief natural inter-sentence breathing pause
                    if not ev.is_set() and idx < len(sentences):
                        self.amplitudeChanged.emit(0.0)
                        for _ in range(4):
                            if ev.is_set():
                                break
                            time.sleep(0.045)
            finally:
                with self._lock:
                    if self._active_stream is stream:
                        self._active_stream = None
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
        except Exception as exc:
            synth_err.append(str(exc))

        prod.join(timeout=1.5)
        with self._lock:
            is_current = (speech_id == 0 or speech_id == self._speech_seq)
        if not self._shutting_down and is_current:
            if synth_err and not ev.is_set():
                self.speechError.emit(synth_err[0])
            elif first_ttfa is not None and not ev.is_set():
                self._last_ttfa_ms = round(first_ttfa, 1)
                self._last_synth_ms = round(total_synth_ms, 1)
                self.metricsMeasured.emit(self._last_ttfa_ms, self._last_synth_ms)
        with self._lock:
            is_current = (speech_id == 0 or speech_id == self._speech_seq)
            if is_current:
                self._playback_state = "idle"
                self._active_detail = "Ready"
                self._last_used_mono = time.monotonic()
        if is_current and not self._shutting_down:
            self.amplitudeChanged.emit(0.0)
            self.speechStateChanged.emit("idle", "Ready")
