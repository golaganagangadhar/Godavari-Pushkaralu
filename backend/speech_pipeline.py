"""
YatraVaani Speech Recognition (AI4Bharat / Whisper) & Indic Voice Response Pipeline.

Supports:
  - ASR (Speech-to-Text):
      1. AI4Bharat IndicConformer / Bhashini REST API (AI4BHARAT_API_URL / BHASHINI_API_KEY)
      2. OpenAI / Groq / Self-Hosted Whisper API (WHISPER_API_URL / OPENAI_API_KEY)
      3. Optional local whisper / faster-whisper package if installed
      4. Zero-cost Browser Indic WebSpeech fallback over WebSocket
  - Real-time PCM16 Energy VAD (silence endpointing for live Exotel/WebSocket calls)
  - Indic TTS (Voice Response):
      1. Optional AI4Bharat Indic-TTS endpoint (INDIC_TTS_URL)
      2. Edge Neural Indic Voices via edge-tts (te-IN-ShrutiNeural, hi-IN-SwaraNeural, ta-IN-PallaviNeural, en-IN-NeerjaNeural)
      3. gTTS fallback
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
import os
import struct
import threading
import urllib.request
import wave
from typing import Any

try:
    import edge_tts  # type: ignore
    HAS_EDGE_TTS = True
except Exception:
    edge_tts = None
    HAS_EDGE_TTS = False

try:
    from gtts import gTTS  # type: ignore
    HAS_GTTS = True
except Exception:
    gTTS = None
    HAS_GTTS = False

INDIC_NEURAL_VOICES = {
    "te": "te-IN-ShrutiNeural",
    "hi": "hi-IN-SwaraNeural",
    "ta": "ta-IN-PallaviNeural",
    "en": "en-IN-NeerjaNeural",
}

_GTTS_MAP = {"te": "te", "hi": "hi", "ta": "ta", "en": "en"}
_TTS_CACHE: dict[tuple[str, str, str], bytes] = {}
_CACHE_LOCK = threading.Lock()


def get_speech_capabilities() -> dict[str, Any]:
    has_ai4bharat_asr = bool(os.environ.get("AI4BHARAT_API_URL") or os.environ.get("BHASHINI_API_KEY"))
    has_whisper_api = bool(os.environ.get("WHISPER_API_URL") or os.environ.get("OPENAI_API_KEY"))
    has_indic_tts = bool(os.environ.get("INDIC_TTS_URL"))
    asr_active = "AI4Bharat / Bhashini" if has_ai4bharat_asr else ("Whisper API" if has_whisper_api else "WebSocket Stream + Browser Indic STT")
    tts_active = (
        "AI4Bharat Indic-TTS"
        if has_indic_tts
        else ("Edge Neural Indic Voices" if HAS_EDGE_TTS else ("gTTS" if HAS_GTTS else "Browser SpeechSynthesis"))
    )
    return {
        "asr_engine": asr_active,
        "ai4bharat_configured": has_ai4bharat_asr,
        "whisper_configured": has_whisper_api,
        "tts_engine": tts_active,
        "edge_tts_available": HAS_EDGE_TTS,
        "gtts_available": HAS_GTTS,
        "indic_tts_configured": has_indic_tts,
    }


def pcm16_rms(pcm_bytes: bytes) -> float:
    """Calculate RMS amplitude (0..32768) of little-endian 16-bit mono PCM audio."""
    n_samples = len(pcm_bytes) // 2
    if n_samples == 0:
        return 0.0
    samples = struct.unpack(f"<{n_samples}h", pcm_bytes[: n_samples * 2])
    mean_sq = sum(s * s for s in samples) / n_samples
    return math.sqrt(mean_sq)


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw PCM16 mono bytes in a standard RIFF WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _transcribe_ai4bharat(wav_bytes: bytes, lang: str) -> dict[str, Any] | None:
    url = os.environ.get("AI4BHARAT_API_URL", "").strip()
    if not url:
        return None
    payload = json.dumps({
        "audioContent": base64.b64encode(wav_bytes).decode("ascii"),
        "language": lang,
        "task": "asr",
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    api_key = os.environ.get("BHASHINI_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = api_key
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = (
        data.get("text")
        or data.get("transcript")
        or (data.get("output", [{}])[0].get("source") if isinstance(data.get("output"), list) and data.get("output") else "")
    )
    return {"ok": bool(text), "engine": "ai4bharat", "text": (text or "").strip()}


def _transcribe_whisper(wav_bytes: bytes, lang: str) -> dict[str, Any] | None:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    whisper_url = os.environ.get("WHISPER_API_URL", "").strip() or (
        "https://api.openai.com/v1/audio/transcriptions" if api_key else ""
    )
    if not whisper_url:
        return None
    boundary = "----YatraVaaniBoundary7f3a"
    model_name = os.environ.get("WHISPER_MODEL", "whisper-1")
    lang_hint = lang if lang in ("te", "hi", "or", "ta", "en") else "en"
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n{model_name}\r\n".encode("utf-8"),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"language\"\r\n\r\n{lang_hint}\r\n".encode("utf-8"),
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"caller.wav\"\r\n"
            f"Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8"),
        wav_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(whisper_url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = (data.get("text") or "").strip()
    return {"ok": bool(text), "engine": "whisper_api", "text": text}


def transcribe_pcm_audio(pcm_bytes: bytes, lang: str = "en", sample_rate: int = 16000) -> dict[str, Any]:
    """Transcribe buffered PCM16 audio via AI4Bharat or Whisper API (safe offline fallback)."""
    if len(pcm_bytes) < 640:
        return {"ok": False, "engine": "none", "text": "", "reason": "Audio too short"}

    wav_bytes = pcm_bytes if pcm_bytes[:4] == b"RIFF" else pcm16_to_wav_bytes(pcm_bytes, sample_rate=sample_rate)

    try:
        res = _transcribe_ai4bharat(wav_bytes, lang)
        if res is not None:
            return res
    except Exception as exc:
        return {"ok": False, "engine": "ai4bharat_error", "text": "", "reason": str(exc)}

    try:
        res = _transcribe_whisper(wav_bytes, lang)
        if res is not None:
            return res
    except Exception as exc:
        return {"ok": False, "engine": "whisper_error", "text": "", "reason": str(exc)}

    return {
        "ok": False,
        "engine": "browser_indic_stt",
        "text": "",
        "reason": "Configure AI4BHARAT_API_URL or OPENAI_API_KEY/WHISPER_API_URL for server-side PSTN ASR.",
    }


async def _edge_tts_bytes(text: str, voice: str) -> bytes:
    comm = edge_tts.Communicate(text=text, voice=voice, rate="+0%")
    chunks: list[bytes] = []
    async for msg in comm.stream():
        if msg.get("type") == "audio":
            chunks.append(msg["data"])
    return b"".join(chunks)


def synthesize_indic_speech(text: str, lang: str = "en") -> tuple[bytes | None, str]:
    """
    Generate MP3 bytes for Indian languages using:
      1. Optional AI4Bharat Indic-TTS REST endpoint (INDIC_TTS_URL)
      2. Microsoft Edge Neural Indic Voices (edge_tts)
      3. gTTS fallback
    Returns (audio_bytes, engine_used).
    """
    clean_text = (text or "").strip()[:450]
    if not clean_text:
        return None, "empty"
    if os.environ.get("YATRA_OFFLINE_MODE") == "1":
        return None, "offline_device_tts"

    # 1. Optional AI4Bharat Indic-TTS endpoint
    indic_url = os.environ.get("INDIC_TTS_URL", "").strip()
    if indic_url:
        cache_key = ("indic_tts", lang, clean_text)
        with _CACHE_LOCK:
            if cache_key in _TTS_CACHE:
                return _TTS_CACHE[cache_key], "ai4bharat_indic_tts"
        try:
            payload = json.dumps({"text": clean_text, "language": lang}).encode("utf-8")
            req = urllib.request.Request(
                indic_url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
            if raw:
                with _CACHE_LOCK:
                    if len(_TTS_CACHE) > 200:
                        _TTS_CACHE.clear()
                    _TTS_CACHE[cache_key] = raw
                return raw, "ai4bharat_indic_tts"
        except Exception:
            pass

    # 2. Edge Neural Indic Voices
    voice = INDIC_NEURAL_VOICES.get(lang)
    if HAS_EDGE_TTS and voice:
        cache_key = ("edge", lang, clean_text)
        with _CACHE_LOCK:
            if cache_key in _TTS_CACHE:
                return _TTS_CACHE[cache_key], f"edge_tts:{voice}"
        try:
            def _run_edge() -> bytes:
                return asyncio.run(_edge_tts_bytes(clean_text, voice))

            box: list[bytes] = []
            evt = threading.Event()

            def _worker() -> None:
                try:
                    box.append(_run_edge())
                except Exception:
                    pass
                finally:
                    evt.set()

            threading.Thread(target=_worker, daemon=True).start()
            if evt.wait(timeout=4.5) and box and box[0]:
                with _CACHE_LOCK:
                    if len(_TTS_CACHE) > 200:
                        _TTS_CACHE.clear()
                    _TTS_CACHE[cache_key] = box[0]
                return box[0], f"edge_tts:{voice}"
        except Exception:
            pass

    # 3. gTTS fallback
    g_lang = _GTTS_MAP.get(lang)
    if HAS_GTTS and g_lang:
        cache_key = ("gtts", lang, clean_text)
        with _CACHE_LOCK:
            if cache_key in _TTS_CACHE:
                return _TTS_CACHE[cache_key], "gtts"
        try:
            box = []
            evt = threading.Event()

            def _g_worker() -> None:
                try:
                    bio = io.BytesIO()
                    gTTS(text=clean_text, lang=g_lang, timeout=2.5).write_to_fp(bio)
                    box.append(bio.getvalue())
                except Exception:
                    pass
                finally:
                    evt.set()

            threading.Thread(target=_g_worker, daemon=True).start()
            if evt.wait(timeout=4.0) and box and box[0]:
                with _CACHE_LOCK:
                    if len(_TTS_CACHE) > 200:
                        _TTS_CACHE.clear()
                    _TTS_CACHE[cache_key] = box[0]
                return box[0], "gtts"
        except Exception:
            pass

    return None, "browser_tts"
