"""Isolated stdio worker running Kokoro-82M ONNX (FP16) outside the core NORYX venv."""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time

import numpy as np
import onnxruntime as ort
from kokoro_onnx import Kokoro


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--voices", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--warmup", action="store_true")
    args = parser.parse_args()

    ort.set_default_logger_severity(3)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, min(4, int(args.threads)))
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

    t0 = time.perf_counter()
    session = ort.InferenceSession(args.model, sess_options=opts, providers=["CPUExecutionProvider"])
    kokoro = Kokoro.from_session(session, args.voices)
    if args.warmup:
        try:
            kokoro.create("Ok.", voice="am_fenrir", speed=1.0, lang="en-us", trim=True)
        except Exception:
            pass
    load_ms = (time.perf_counter() - t0) * 1000.0
    sys.stdout.write(json.dumps({"event": "ready", "load_ms": round(load_ms, 1)}) + "\n")
    sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        if req.get("cmd") == "quit":
            break
        text = str(req.get("text", "")).strip()
        voice = str(req.get("voice", "bm_george"))
        lang = str(req.get("lang", "en-gb"))
        speed = float(min(1.5, max(0.65, float(req.get("speed", 1.0)))))
        if not text:
            sys.stdout.write(json.dumps({"ok": False, "error": "empty text"}) + "\n")
            sys.stdout.flush()
            continue
        try:
            ts = time.perf_counter()
            audio, sr = kokoro.create(text, voice=voice, speed=speed, lang=lang, trim=True)
            synth_ms = (time.perf_counter() - ts) * 1000.0
            arr = np.asarray(audio, dtype="<f4").ravel()
            b64 = base64.b64encode(arr.tobytes()).decode("ascii")
            sys.stdout.write(
                json.dumps(
                    {
                        "ok": True,
                        "sample_rate": int(sr),
                        "synth_ms": round(synth_ms, 1),
                        "pcm_f32_b64": b64,
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
        except Exception as exc:
            sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
