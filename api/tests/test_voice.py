import array
import base64
import math
import wave
from io import BytesIO
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from app.auth import User
from app.config import Settings
from app.domain.contracts import Problem
from app.providers.voice import (
    ROLE_SPEAKERS,
    VoiceProvider,
    _synthetic_wav_base64,
    validate_audio_upload,
)

USER = User(uuid4(), uuid4())
CFG = Settings(
    "https://test.supabase.co",
    "sb_publishable_fake",
    "fake",
    sarvam_key="k",
    practice_bulbul_bound="0.5",
    practice_saaras_bound="0.5",
)


def _make_wav(duration_s: float = 0.3, amplitude: int = 6000) -> bytes:
    rate = 8000
    frames = int(rate * duration_s)
    samples = array.array(
        "h",
        [
            int(amplitude * math.sin(2 * math.pi * 440 * i / rate))
            for i in range(frames)
        ],
    )
    buf = BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())
    return buf.getvalue()


def test_validate_audio_upload_guards():
    good = base64.b64encode(_make_wav(0.3)).decode("ascii")
    raw, fname, mime = validate_audio_upload(good, "audio/wav; charset=binary", 300)
    assert len(raw) > 64 and fname == "clip.wav" and mime == "audio/wav"

    with pytest.raises(Problem) as exc:
        validate_audio_upload("not-base64!!!", "audio/webm", 1000)
    assert exc.value.status == 422

    with pytest.raises(Problem) as exc:
        validate_audio_upload(good, "application/pdf", 1000)
    assert exc.value.status == 422

    with pytest.raises(Problem) as exc:
        validate_audio_upload(good, "audio/wav", 31_000)
    assert exc.value.status == 422

    silent = base64.b64encode(_make_wav(0.3, amplitude=0)).decode("ascii")
    with pytest.raises(Problem) as exc:
        validate_audio_upload(silent, "audio/wav", 300)
    assert exc.value.status == 422 and "silent" in exc.value.message.lower()

    tiny = base64.b64encode(b"tiny").decode("ascii")
    with pytest.raises(Problem) as exc:
        validate_audio_upload(tiny, "audio/webm", 300)
    assert exc.value.status == 422

    too_big = base64.b64encode(b"x" * 5_000_001).decode("ascii")
    with pytest.raises(Problem) as exc:
        validate_audio_upload(too_big, "audio/webm", 300)
    assert exc.value.status == 413


def test_simulated_tts_distinct_role_voices_and_stt_codemix():
    store = MagicMock()
    provider = VoiceProvider(Settings("", "", ""), store)
    tid = uuid4()

    pros = provider.synthesize(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        turn_id=tid,
        role="prosecutor",
        text="Test question?",
    )
    wit = provider.synthesize(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        turn_id=tid,
        role="expert_witness",
        text="Follow-up question?",
    )
    assert pros.simulated is True and wit.simulated is True
    assert pros.speaker != wit.speaker
    assert pros.audio_base64 != wit.audio_base64
    assert store.reserve.call_count == 0

    stt = provider.transcribe(
        user=USER,
        request_id=uuid4(),
        mode="simulated",
        turn_id=tid,
        audio_bytes=_make_wav(),
        filename="clip.wav",
        mime_type="audio/wav",
        duration_ms=300,
        language_code="te-IN",
    )
    assert stt.simulated is True and "overfitting" in stt.transcript.lower()
    assert store.reserve.call_count == 0


def test_live_bulbul_success_and_failures():
    valid_b64 = _synthetic_wav_base64("prosecutor")

    for case, expected_outcome in (
        ("ok", "ok"),
        ("http_400", "failed"),
        ("timeout", "unknown"),
        ("bad_wav", "failed"),
    ):
        store = MagicMock()
        captured = {}

        def respond(req: httpx.Request, case=case, captured=captured):
            captured["path"] = req.url.path
            captured["json"] = req.read().decode("utf-8")
            if case == "http_400":
                return httpx.Response(400, json={"error": "bad speaker"})
            if case == "timeout":
                raise httpx.ReadTimeout("timeout")
            if case == "bad_wav":
                return httpx.Response(200, json={"audios": ["not-a-wav"]})
            return httpx.Response(
                200,
                json={
                    "audios": [valid_b64],
                    "usage": {"characters": 18, "ignored": "secret"},
                },
            )

        provider = VoiceProvider(CFG, store, httpx.MockTransport(respond))
        if case == "ok":
            res = provider.synthesize(
                user=USER,
                request_id=uuid4(),
                mode="live",
                turn_id=uuid4(),
                role="prosecutor",
                text="How do you test it?",
            )
            assert res.speaker == ROLE_SPEAKERS["prosecutor"]
            assert res.simulated is False
            assert captured["path"] == "/text-to-speech"
            assert "bulbul:v4-flash" in captured["json"]
            assert store.finish.call_args.args[4] == {"characters": 18}
        else:
            with pytest.raises(Problem):
                provider.synthesize(
                    user=USER,
                    request_id=uuid4(),
                    mode="live",
                    turn_id=uuid4(),
                    role="prosecutor",
                    text="How do you test it?",
                )
        assert store.reserve.call_count == 1
        assert store.finish.call_args.args[2] == expected_outcome


def test_live_saaras_codemix_and_failures():
    raw_wav = _make_wav(0.3)

    for case, expected_outcome in (
        ("ok", "ok"),
        ("empty", "failed"),
        ("http_500", "unknown"),
        ("timeout", "unknown"),
    ):
        store = MagicMock()
        captured = {}

        def respond(req: httpx.Request, case=case, captured=captured):
            captured["path"] = req.url.path
            captured["body"] = req.read()
            if case == "empty":
                return httpx.Response(200, json={"transcript": "   "})
            if case == "http_500":
                return httpx.Response(500, text="boom")
            if case == "timeout":
                raise httpx.ReadTimeout("timeout")
            return httpx.Response(
                200,
                json={
                    "transcript": "  Nenu independent test set lo test chestanu.  ",
                    "usage": {"duration": 1.2, "leak": "x"},
                },
            )

        provider = VoiceProvider(CFG, store, httpx.MockTransport(respond))
        if case == "ok":
            res = provider.transcribe(
                user=USER,
                request_id=uuid4(),
                mode="live",
                turn_id=uuid4(),
                audio_bytes=raw_wav,
                filename="clip.wav",
                mime_type="audio/wav",
                duration_ms=300,
                language_code="te-IN",
            )
            assert res.simulated is False
            assert res.transcript == "Nenu independent test set lo test chestanu."
            assert captured["path"] == "/speech-to-text"
            assert b"codemix" in captured["body"]
            assert b"saaras:v4" in captured["body"]
            assert store.finish.call_args.args[4] == {"duration": 1.2}
        else:
            with pytest.raises(Problem):
                provider.transcribe(
                    user=USER,
                    request_id=uuid4(),
                    mode="live",
                    turn_id=uuid4(),
                    audio_bytes=raw_wav,
                    filename="clip.wav",
                    mime_type="audio/wav",
                    duration_ms=300,
                    language_code="te-IN",
                )
        assert store.reserve.call_count == 1
        assert store.finish.call_args.args[2] == expected_outcome
