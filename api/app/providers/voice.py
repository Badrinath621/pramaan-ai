"""Voice adapters: live Bulbul v4 Flash TTS + Saaras v4 STT and offline synthetic doubles.

Raw audio bytes are strictly transient (kept in memory only for the duration of a single
request and never written to disk, database tables, replay caches, or logs).
"""

import array
import base64
import binascii
import math
import time
import wave
from io import BytesIO
from typing import Literal
from uuid import UUID

import httpx

from app.domain.contracts import (
    Mode,
    Problem,
    SpeechResult,
    TranscribeResult,
)
from app.providers.sarvam import units

MAX_AUDIO_BYTES = 5_000_000
MAX_TTS_WAV_BYTES = 4_000_000
MAX_DURATION_MS = 30_000
MIN_AUDIO_BYTES = 64
MAX_TRANSCRIPT_CHARS = 4000
VOICE_TIMEOUT_SECONDS = 30

ALLOWED_AUDIO_MIMES: dict[str, str] = {
    "audio/webm": "webm",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/ogg": "ogg",
    "audio/mp4": "mp4",
    "audio/m4a": "m4a",
    "audio/x-m4a": "m4a",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/aac": "aac",
    "audio/flac": "flac",
}

# Distinct Bulbul v4 Flash persona speakers per role.
ROLE_SPEAKERS: dict[str, str] = {
    "prosecutor": "shubh_enhi_ads",
    "expert_witness": "simran_en_customer",
    "interviewer": "shubh_en_narration",
    "judge": "simran_en_customer",
}

ROLE_TONE_HZ: dict[str, float] = {
    "prosecutor": 330.0,
    "expert_witness": 440.0,
    "interviewer": 523.25,
    "judge": 392.0,
}

USAGE_KEYS = (
    "characters",
    "duration",
    "input_tokens",
    "output_tokens",
    "total_tokens",
)


def _safe_usage(data: dict) -> dict:
    raw = data.get("usage")
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if k in USAGE_KEYS and type(v) in (int, float) and 0 <= v < 10**12
    }


def _normalize_mime(raw_mime: str) -> str:
    base = raw_mime.split(";", 1)[0].strip().lower()
    if base not in ALLOWED_AUDIO_MIMES:
        raise Problem(
            422,
            "Unsupported audio format. Record with your browser mic (webm/wav/ogg/mp4) or type your answer.",
        )
    return base


def _check_wav_audio(raw: bytes) -> None:
    try:
        with wave.open(BytesIO(raw), "rb") as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
            width = wav.getsampwidth()
            channels = wav.getnchannels()
            if rate <= 0 or frames <= 0 or channels <= 0:
                raise ValueError("empty wav")
            duration_s = frames / rate
            if duration_s > 30.5:
                raise Problem(
                    422,
                    "Audio clips are limited to 30 seconds. Split into shorter clips or type your answer.",
                )
            pcm = wav.readframes(frames)
            if not pcm:
                raise Problem(
                    422,
                    "Recording looks empty or silent. Speak closer to the mic or type your answer.",
                )
            if width == 2:
                samples = array.array("h")
                samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
                if samples and max(abs(s) for s in samples) < 40:
                    raise Problem(
                        422,
                        "Recording looks silent. Check your microphone input or type your answer.",
                    )
            elif width == 1 and max(abs(b - 128) for b in pcm) < 2:
                raise Problem(
                    422,
                    "Recording looks silent. Check your microphone input or type your answer.",
                )
    except Problem:
        raise
    except (wave.Error, EOFError, ValueError):
        raise Problem(
            422,
            "Could not read that audio clip. Record again or type your answer.",
        ) from None


def validate_audio_upload(
    audio_base64: str,
    mime_type: str,
    duration_ms: int,
) -> tuple[bytes, str, str]:
    """Decode and validate an audio clip strictly in memory."""
    if duration_ms <= 0 or duration_ms > MAX_DURATION_MS:
        raise Problem(
            422,
            "Audio clips must be between 0.1 and 30 seconds. Record a shorter clip or type your answer.",
        )
    norm_mime = _normalize_mime(mime_type)
    try:
        raw = base64.b64decode(audio_base64, validate=True)
    except (binascii.Error, ValueError):
        raise Problem(
            422, "Audio data was invalid. Record again or type your answer."
        ) from None
    if len(raw) < MIN_AUDIO_BYTES:
        raise Problem(
            422,
            "Recording looks empty or silent. Speak closer to the mic or type your answer.",
        )
    if len(raw) > MAX_AUDIO_BYTES:
        raise Problem(
            413,
            "Audio clip is too large (max 5 MB). Record a shorter clip or type your answer.",
        )
    if norm_mime in ("audio/wav", "audio/x-wav", "audio/wave"):
        _check_wav_audio(raw)
    ext = ALLOWED_AUDIO_MIMES[norm_mime]
    return raw, f"clip.{ext}", norm_mime


def _synthetic_wav_base64(role: str) -> str:
    """Produce a short, valid, role-pitched WAV clip for offline simulation."""
    rate = 16000
    duration_s = 0.45
    freq = ROLE_TONE_HZ.get(role, 400.0)
    count = int(rate * duration_s)
    samples = array.array("h")
    for i in range(count):
        env = min(1.0, i / 400.0, (count - i) / 800.0)
        samples.append(int(7000 * env * math.sin(2.0 * math.pi * freq * (i / rate))))
    buf = BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _validate_tts_wav(encoded: str) -> None:
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("invalid base64 audio") from None
    if not raw or len(raw) > MAX_TTS_WAV_BYTES:
        raise ValueError("invalid tts wav size")
    with wave.open(BytesIO(raw), "rb") as wav:
        frames = wav.getnframes()
        rate = wav.getframerate()
        if rate <= 0 or not 0 < frames <= 60 * rate:
            raise ValueError("invalid tts wav duration")
        pcm = wav.readframes(frames)
        if len(pcm) != frames * wav.getsampwidth() * wav.getnchannels():
            raise ValueError("truncated tts wav")


class VoiceProvider:
    def __init__(self, settings, store, transport=None):
        self.cfg = settings
        self.store = store
        self.transport = transport

    @property
    def tts_ready(self) -> bool:
        if not self.cfg.sarvam_key:
            return False
        try:
            units(self.cfg.practice_bulbul_bound)
            return True
        except Problem:
            return False

    @property
    def stt_ready(self) -> bool:
        if not self.cfg.sarvam_key:
            return False
        try:
            units(self.cfg.practice_saaras_bound)
            return True
        except Problem:
            return False

    def _bound(self, value: str, env_name: str) -> int:
        if not self.cfg.sarvam_key:
            raise Problem(503, "Sarvam access is missing. Configure SARVAM_API_KEY.")
        try:
            return units(value)
        except Problem:
            raise Problem(
                503,
                f"Set a verified {env_name} credit limit before using live voice.",
            ) from None

    def synthesize(
        self,
        *,
        user,
        request_id: UUID,
        mode: Mode,
        turn_id: UUID,
        role: Literal["prosecutor", "expert_witness", "judge", "interviewer"],
        text: str,
        language_code: Literal["en-IN", "te-IN"] = "en-IN",
    ) -> SpeechResult:
        speaker = ROLE_SPEAKERS.get(role, "simran_en_customer")
        if mode == "simulated":
            return SpeechResult(
                turn_id=turn_id,
                role=role,
                speaker=speaker,
                language_code=language_code,
                audio_base64=_synthetic_wav_base64(role),
                mime_type="audio/wav",
                simulated=True,
            )

        cost = self._bound(self.cfg.practice_bulbul_bound, "PRACTICE_MAX_BULBUL")
        self.store.reserve(user, request_id, "bulbul", cost)
        started = time.monotonic()
        usage: dict = {}
        outcome = "unknown"
        audio_b64: str | None = None
        err_msg = "Voice playback unavailable. You can still read the question text."
        err_status = 502
        try:
            with httpx.Client(
                base_url="https://api.sarvam.ai",
                timeout=VOICE_TIMEOUT_SECONDS,
                transport=self.transport,
                headers={"api-subscription-key": self.cfg.sarvam_key},
            ) as client:
                data = (
                    client.post(
                        "/text-to-speech",
                        json={
                            "model": "bulbul:v4-flash",
                            "language_code": language_code,
                            "speaker": speaker,
                            "text": text[:2000],
                            "output_audio_codec": "wav",
                        },
                    )
                    .raise_for_status()
                    .json()
                )
            usage = _safe_usage(data)
            encoded = data["audios"][0]
            if not isinstance(encoded, str) or not encoded:
                raise ValueError("empty audio")
            _validate_tts_wav(encoded)
            audio_b64 = encoded
            outcome = "ok"
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            outcome = "failed" if 400 <= code < 500 else "unknown"
            err_status = 502 if code >= 500 else 503
            err_msg = (
                f"Voice playback returned HTTP {code}. "
                "The question text is still available below."
            )
        except (TimeoutError, httpx.RequestError):
            err_status = 504
            err_msg = (
                "Voice playback timed out or was unreachable. "
                "Read the question below or retry playback."
            )
        except (ValueError, KeyError, IndexError, TypeError, EOFError, wave.Error):
            outcome = "failed"
            err_status = 502
            err_msg = "Voice playback returned unexpected audio data. You can still read the question text."
        elapsed_ms = round((time.monotonic() - started) * 1000)
        self.store.finish(user, request_id, outcome, elapsed_ms, usage)
        if audio_b64 is None:
            raise Problem(err_status, err_msg)
        return SpeechResult(
            turn_id=turn_id,
            role=role,
            speaker=speaker,
            language_code=language_code,
            audio_base64=audio_b64,
            mime_type="audio/wav",
            simulated=False,
        )

    def transcribe(
        self,
        *,
        user,
        request_id: UUID,
        mode: Mode,
        turn_id: UUID,
        audio_bytes: bytes,
        filename: str,
        mime_type: str,
        duration_ms: int,
        language_code: Literal["en-IN", "te-IN"] = "en-IN",
    ) -> TranscribeResult:
        try:
            if mode == "simulated":
                sample = (
                    "Nenu model overfitting avoid cheyadaniki independent test set of unseen examples lo evaluate chestanu."
                    if language_code == "te-IN"
                    else "I would evaluate generalization on an independent labeled test set of unseen examples."
                )
                return TranscribeResult(
                    turn_id=turn_id,
                    transcript=sample,
                    language_code=language_code,
                    duration_ms=duration_ms,
                    simulated=True,
                )

            cost = self._bound(self.cfg.practice_saaras_bound, "PRACTICE_MAX_SAARAS")
            self.store.reserve(user, request_id, "saaras", cost)
            started = time.monotonic()
            usage: dict = {}
            outcome = "unknown"
            transcript: str | None = None
            err_msg = "Transcription failed. Your previous text is unchanged — retry or keep typing."
            err_status = 502
            try:
                with httpx.Client(
                    base_url="https://api.sarvam.ai",
                    timeout=VOICE_TIMEOUT_SECONDS,
                    transport=self.transport,
                    headers={"api-subscription-key": self.cfg.sarvam_key},
                ) as client:
                    data = (
                        client.post(
                            "/speech-to-text",
                            files={"file": (filename, audio_bytes, mime_type)},
                            data={
                                "model": "saaras:v4",
                                "mode": "codemix",
                                "language_code": language_code,
                            },
                        )
                        .raise_for_status()
                        .json()
                    )
                usage = _safe_usage(data)
                raw_text = data.get("transcript")
                if not isinstance(raw_text, str):
                    raise TypeError("missing transcript")
                cleaned = " ".join(raw_text.split()).strip()
                if not cleaned:
                    outcome = "failed"
                    err_status = 422
                    err_msg = "No speech was detected in that clip. Speak closer to the mic or type your answer."
                elif len(cleaned) > MAX_TRANSCRIPT_CHARS:
                    outcome = "failed"
                    err_status = 422
                    err_msg = "Transcript exceeded 4000 characters. Record a shorter clip or edit your typed answer."
                else:
                    transcript = cleaned
                    outcome = "ok"
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                outcome = "failed" if 400 <= code < 500 else "unknown"
                err_status = 502 if code >= 500 else 503
                err_msg = (
                    f"Transcription returned HTTP {code}. "
                    "Your draft text is safe — retry or continue typing."
                )
            except (TimeoutError, httpx.RequestError):
                err_status = 504
                err_msg = (
                    "Transcription timed out or was unreachable. "
                    "Your draft text is safe — continue typing or retry."
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                outcome = "failed"
                err_status = 502
                err_msg = "Transcription returned an unexpected response. Continue typing or retry."
            elapsed_ms = round((time.monotonic() - started) * 1000)
            self.store.finish(user, request_id, outcome, elapsed_ms, usage)
            if transcript is None:
                raise Problem(err_status, err_msg)
            return TranscribeResult(
                turn_id=turn_id,
                transcript=transcript,
                language_code=language_code,
                duration_ms=duration_ms,
                simulated=False,
            )
        finally:
            # Drop local reference immediately; raw audio is never persisted.
            audio_bytes = b""
