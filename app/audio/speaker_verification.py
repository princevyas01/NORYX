"""Owner speaker enrollment and runtime verification via WeSpeaker ONNX + Windows DPAPI."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import threading
import time
from typing import List, Optional

import numpy as np
from PySide6.QtCore import QObject, Signal
import sherpa_onnx

from app.audio.vad import SileroVadEngine
from app.security.local_storage import read_protected_file, write_protected_file

ENROLLMENT_PROMPTS: List[str] = [
    "Noryx stays completely local on this Windows computer.",
    "Open Visual Studio Code and check my active workspace.",
    "Please open my downloads folder and find the quarterly report.",
    "Switch to Google Chrome at normal speaking speed.",
    "Set the system volume to thirty percent right now.",
    "Hey Noryx, launch Calculator and File Explorer.",
    "Read carefully: verify sample seven with steady natural voice.",
    "Stop listening immediately when I press mute microphone.",
]


@dataclass(frozen=True)
class OwnerVoiceProfile:
    """Minimal local owner speaker reference persisted via Windows DPAPI."""

    centroid: List[float]
    sample_count: int
    consistency_scores: List[float]
    mean_consistency: float
    threshold: float
    enrolled_at: str
    model_name: str


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of runtime speaker verification."""

    accepted: bool
    score: float
    threshold: float
    voiced_seconds: float
    latency_ms: float
    reason: str


@dataclass(frozen=True)
class SpeakerConfig:
    model_path: Path
    profile_path: Path
    num_threads: int = 2
    required_samples: int = 8
    max_samples: int = 10
    similarity_threshold: float = 0.55
    min_voiced_seconds: float = 0.55
    min_enroll_voiced_seconds: float = 0.85


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).ravel()
    norm = float(np.linalg.norm(arr))
    return (arr / norm).astype(np.float32) if norm > 1e-8 else arr


class SpeakerVerifier(QObject):
    """WeSpeaker ResNet34-LM owner profile builder and calibrated cosine verifier."""

    profileChanged = Signal(bool, str)
    enrollmentUpdated = Signal(int, int, str)
    verificationError = Signal(str)

    def __init__(
        self,
        config: SpeakerConfig,
        vad_engine: Optional[SileroVadEngine] = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._cfg = config
        self._vad = vad_engine
        self._lock = threading.RLock()
        self._extractor: Optional[sherpa_onnx.SpeakerEmbeddingExtractor] = None
        self._profile: Optional[OwnerVoiceProfile] = None
        self._centroid_vec: Optional[np.ndarray] = None
        self._pending_embeddings: List[np.ndarray] = []
        self._last_error = ""

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._extractor is not None

    @property
    def is_enrolled(self) -> bool:
        with self._lock:
            return self._profile is not None and self._centroid_vec is not None

    @property
    def profile(self) -> Optional[OwnerVoiceProfile]:
        with self._lock:
            return self._profile

    @property
    def threshold(self) -> float:
        return float(self._cfg.similarity_threshold)

    @property
    def enrollment_count(self) -> int:
        with self._lock:
            return len(self._pending_embeddings)

    @property
    def required_samples(self) -> int:
        return int(self._cfg.required_samples)

    @property
    def last_error(self) -> str:
        return self._last_error

    def start(self) -> bool:
        """Load WeSpeaker ONNX extractor and decrypt existing DPAPI profile if present."""
        with self._lock:
            if self._extractor is not None:
                return True
            self._last_error = ""
            if not self._cfg.model_path.is_file():
                self._last_error = f"Missing speaker embedding model: {self._cfg.model_path.name}"
                self.verificationError.emit(self._last_error)
                self.profileChanged.emit(False, self._last_error)
                return False

            try:
                ext_cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(self._cfg.model_path),
                    num_threads=max(1, int(self._cfg.num_threads)),
                    provider="cpu",
                )
                self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(ext_cfg)
            except Exception as exc:
                self._last_error = f"Speaker model initialization failed: {exc}"
                self._extractor = None
                self.verificationError.emit(self._last_error)
                self.profileChanged.emit(False, self._last_error)
                return False

            self._load_dpapi_profile_locked()
            return True

    def stop(self) -> None:
        with self._lock:
            self._pending_embeddings.clear()
            self._extractor = None

    def _load_dpapi_profile_locked(self) -> None:
        p = self._cfg.profile_path
        if not p.is_file():
            self._profile = None
            self._centroid_vec = None
            self.profileChanged.emit(False, "Not enrolled (no local DPAPI voice profile)")
            return
        try:
            raw_json = read_protected_file(p).decode("utf-8")
            data = json.loads(raw_json)
            prof = OwnerVoiceProfile(
                centroid=[float(x) for x in data["centroid"]],
                sample_count=int(data["sample_count"]),
                consistency_scores=[float(x) for x in data["consistency_scores"]],
                mean_consistency=float(data["mean_consistency"]),
                threshold=float(data.get("threshold", self._cfg.similarity_threshold)),
                enrolled_at=str(data["enrolled_at"]),
                model_name=str(data["model_name"]),
            )
            vec = _l2_normalize(np.asarray(prof.centroid, dtype=np.float32))
            if self._extractor is not None and len(vec) != self._extractor.dim:
                raise ValueError(f"Profile dim {len(vec)} != model dim {self._extractor.dim}")
            self._profile = prof
            self._centroid_vec = vec
            self.profileChanged.emit(
                True,
                f"Enrolled ({prof.sample_count} samples · mean consistency {prof.mean_consistency:.3f} · DPAPI protected)",
            )
        except Exception as exc:
            self._profile = None
            self._centroid_vec = None
            self._last_error = f"Failed to decrypt local DPAPI voice profile: {exc}"
            self.verificationError.emit(self._last_error)
            self.profileChanged.emit(False, "DPAPI voice profile invalid/unreadable — re-enrollment required")

    def _preprocess_audio(self, audio_16k: np.ndarray) -> np.ndarray:
        """Consistent preprocessing shared by enrollment and runtime verification."""
        arr = np.ascontiguousarray(audio_16k, dtype=np.float32).ravel()
        if self._vad is not None:
            voiced = self._vad.extract_voiced_audio(arr)
            return voiced
        return arr

    def _extract_embedding(self, audio_16k: np.ndarray, *, min_voiced_s: float) -> tuple[Optional[np.ndarray], float, str]:
        if self._extractor is None:
            return None, 0.0, "Speaker embedding model is not loaded"

        voiced = self._preprocess_audio(audio_16k)
        voiced_s = round(len(voiced) / 16000.0, 2)
        if voiced_s < min_voiced_s:
            return None, voiced_s, f"Speech too short ({voiced_s:.2f}s voiced < {min_voiced_s:.2f}s minimum)"

        rms = float(np.sqrt(np.mean(voiced * voiced)))
        if rms < 0.004:
            return None, voiced_s, f"Microphone input too quiet (RMS {rms:.4f})"
        if rms < 0.08:
            gain = min(6.0, 0.08 / rms)
            voiced = np.ascontiguousarray(np.clip(voiced * gain, -0.95, 0.95), dtype=np.float32)

        st = self._extractor.create_stream()
        st.accept_waveform(16000, voiced)
        st.input_finished()
        if not self._extractor.is_ready(st):
            return None, voiced_s, "Insufficient acoustic frames for speaker embedding"

        raw_vec = np.asarray(self._extractor.compute(st), dtype=np.float32)
        return _l2_normalize(raw_vec), voiced_s, "ok"

    # --- Enrollment Flow (In-Memory Recordings -> DPAPI Vector Only) ---
    def start_enrollment(self) -> None:
        with self._lock:
            self._pending_embeddings.clear()
        self.enrollmentUpdated.emit(0, self._cfg.required_samples, "Ready — speak Prompt 1 clearly")

    def cancel_enrollment(self) -> None:
        with self._lock:
            self._pending_embeddings.clear()
        self.enrollmentUpdated.emit(0, self._cfg.required_samples, "Enrollment cancelled (temporary samples discarded)")

    def add_enrollment_sample(self, audio_16k: np.ndarray) -> tuple[bool, float, str]:
        """Compute embedding from in-memory audio and discard PCM immediately."""
        with self._lock:
            if not self.is_loaded and not self.start():
                return False, 0.0, self._last_error or "Speaker model unavailable"
            if len(self._pending_embeddings) >= self._cfg.max_samples:
                return False, 0.0, "Maximum enrollment samples reached; click Complete Enrollment"

            vec, voiced_s, reason = self._extract_embedding(
                audio_16k,
                min_voiced_s=self._cfg.min_enroll_voiced_seconds,
            )
            if vec is None:
                self.enrollmentUpdated.emit(len(self._pending_embeddings), self._cfg.required_samples, reason)
                return False, voiced_s, reason

            # Reject accidental vastly mismatched sample (>0.40 deviation when 3+ samples exist)
            if len(self._pending_embeddings) >= 3:
                running_mean = _l2_normalize(np.mean(np.stack(self._pending_embeddings), axis=0))
                consistency = float(np.dot(running_mean, vec))
                if consistency < 0.45:
                    msg = f"Sample rejected (speaker consistency {consistency:.2f} < 0.45 — retry cleanly in owner's voice)"
                    self.enrollmentUpdated.emit(len(self._pending_embeddings), self._cfg.required_samples, msg)
                    return False, voiced_s, msg

            self._pending_embeddings.append(vec)
            count = len(self._pending_embeddings)
            msg = f"Captured sample {count}/{self._cfg.required_samples} ({voiced_s:.1f}s voiced)"
            self.enrollmentUpdated.emit(count, self._cfg.required_samples, msg)
            return True, voiced_s, msg

    def finalize_enrollment(self) -> tuple[bool, Optional[OwnerVoiceProfile], str]:
        """Aggregate embeddings via L2-normalized centroid and persist encrypted DPAPI file."""
        with self._lock:
            count = len(self._pending_embeddings)
            if count < self._cfg.required_samples:
                msg = f"Need {self._cfg.required_samples} recordings before saving (currently {count})"
                return False, None, msg

            stacked = np.stack(self._pending_embeddings, axis=0)
            centroid = _l2_normalize(np.mean(stacked, axis=0))
            consistencies = [round(float(np.dot(centroid, v)), 4) for v in self._pending_embeddings]
            mean_cons = round(float(np.mean(consistencies)), 4)

            prof = OwnerVoiceProfile(
                centroid=[round(float(x), 7) for x in centroid.tolist()],
                sample_count=count,
                consistency_scores=consistencies,
                mean_consistency=mean_cons,
                threshold=float(self._cfg.similarity_threshold),
                enrolled_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                model_name=self._cfg.model_path.name,
            )
            payload = json.dumps(asdict(prof)).encode("utf-8")
            try:
                write_protected_file(self._cfg.profile_path, payload)
            except Exception as exc:
                msg = f"Failed to protect profile via Windows DPAPI: {exc}"
                self.verificationError.emit(msg)
                return False, None, msg

            self._pending_embeddings.clear()
            self._profile = prof
            self._centroid_vec = centroid
            detail = f"Enrolled ({count} samples · consistency {mean_cons:.3f} · DPAPI protected)"
            self.profileChanged.emit(True, detail)
            return True, prof, detail

    def remove_profile(self) -> None:
        """Delete the local DPAPI profile and disable voice-verified activation immediately."""
        with self._lock:
            self._pending_embeddings.clear()
            self._profile = None
            self._centroid_vec = None
            try:
                if self._cfg.profile_path.exists():
                    self._cfg.profile_path.unlink()
            except Exception as exc:
                self._last_error = f"Failed removing DPAPI profile: {exc}"
                self.verificationError.emit(self._last_error)
        self.profileChanged.emit(False, "Profile removed — voice-verified activation disabled until re-enrolled")

    # --- Runtime Verification ---
    def verify(self, audio_16k: np.ndarray) -> VerificationResult:
        """Compare speech sample against DPAPI owner profile using calibrated cosine similarity."""
        t0 = time.perf_counter()
        with self._lock:
            if not self.is_enrolled or self._centroid_vec is None or self._profile is None:
                return VerificationResult(
                    accepted=False,
                    score=0.0,
                    threshold=self.threshold,
                    voiced_seconds=0.0,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    reason="No enrolled owner profile",
                )
            if not self.is_loaded and not self.start():
                return VerificationResult(
                    accepted=False,
                    score=0.0,
                    threshold=self.threshold,
                    voiced_seconds=0.0,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    reason=self._last_error or "Speaker model unavailable",
                )

            vec, voiced_s, msg = self._extract_embedding(audio_16k, min_voiced_s=self._cfg.min_voiced_seconds)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            thresh = float(self._profile.threshold)
            if vec is None:
                return VerificationResult(
                    accepted=False,
                    score=0.0,
                    threshold=thresh,
                    voiced_seconds=voiced_s,
                    latency_ms=latency_ms,
                    reason=msg,
                )

            score = round(float(np.dot(self._centroid_vec, vec)), 4)
            accepted = score >= thresh
            detail = (
                f"Owner verified (cosine={score:.3f} >= {thresh:.2f})"
                if accepted
                else f"Rejected speaker (cosine={score:.3f} < {thresh:.2f})"
            )
            return VerificationResult(
                accepted=accepted,
                score=score,
                threshold=thresh,
                voiced_seconds=voiced_s,
                latency_ms=latency_ms,
                reason=detail,
            )
