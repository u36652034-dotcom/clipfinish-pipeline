"""transcribe.py — speech-to-text with word timings (optional).

faster-whisper, tiny model, CPU int8. Installed as the `transcribe` extra
(`pip install "clipfinish[transcribe]"`), NOT a base dependency — the base
install stays opencv + numpy only.

The wav is decoded with the stdlib `wave` module into a numpy array and
passed straight to faster-whisper, so no PyAV version dependency.
First use downloads the tiny model (~75 MB) to the HF cache; after that
it works offline.
"""
from __future__ import annotations

import subprocess
import wave

import numpy as np


class TranscribeUnavailable(Exception):
    """faster-whisper is not installed or the model cannot load."""


class TranscribeError(Exception):
    pass


def extract_wav(src: str, out: str) -> str:
    """16 kHz mono wav for the transcriber. Raises TranscribeError."""
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", src, "-vn",
         "-ac", "1", "-ar", "16000", out],
        capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise TranscribeError(f"wav extract failed: {(r.stderr or '')[-200:]}")
    return out


def _load_audio(wav_path: str) -> tuple[np.ndarray, int]:
    with wave.open(wav_path, "rb") as w:
        n = w.getnframes()
        sr = w.getframerate()
        raw = w.readframes(n)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, sr


def transcribe(wav_path: str, model_name: str = "tiny") -> dict:
    """Returns {"language": str, "segments": [{start, end, text, words}]}
    with word-level timings. Raises TranscribeUnavailable / TranscribeError.
    """
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise TranscribeUnavailable(
            "faster-whisper not installed "
            "(pip install \"clipfinish[transcribe]\")") from e
    audio, sr = _load_audio(wav_path)
    if audio.size == 0 or sr != 16000:
        raise TranscribeError("empty or wrong-rate wav")
    try:
        model = WhisperModel(model_name, device="cpu", compute_type="int8")
        segments, info = model.transcribe(
            audio, word_timestamps=True, language="en")
        out = []
        for s in segments:
            words = [{"start": round(w.start, 3), "end": round(w.end, 3),
                      "word": w.word.strip()}
                     for w in (s.words or []) if w.word.strip()]
            out.append({"start": round(s.start, 3), "end": round(s.end, 3),
                        "text": s.text.strip(), "words": words})
        return {"language": info.language, "segments": out}
    except TranscribeUnavailable:
        raise
    except Exception as e:
        raise TranscribeError(f"transcription failed: {e}") from e


def transcript_text(transcript: dict | None) -> str:
    """One line per segment, with timings — the form the LLM reads."""
    if not transcript:
        return ""
    lines = []
    for s in transcript.get("segments", []):
        lines.append(f"[{s['start']:.2f}-{s['end']:.2f}] {s['text']}")
    return "\n".join(lines)
