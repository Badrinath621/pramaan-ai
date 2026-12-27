import base64
import json
import time
import wave
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import jwt
import pytest
from app.auth import Auth, User
from app.config import Settings
from app.domain.contracts import Problem
from app.main import create_app
from app.providers.sarvam import SENTENCE, Probes, units
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

user = User(uuid4(), uuid4())
cfg = Settings(
    "https://test.supabase.co",
    "sb_publishable_fake",
    "fake",
    sarvam_key="server-only",
    operator=str(user.id),
    probes=True,
    bounds=dict.fromkeys(("105b", "bulbul", "prism", "document", "saaras"), "0.005"),
)


def test_no_credentials():
    app = create_app(Settings("", "", ""))
    client = TestClient(app)
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/config").status_code == 503
    assert client.get("/api/v1/sessions?mode=live").status_code == 401
    assert client.post("/api/v1/probes/bulbul").status_code == 401
    public = TestClient(create_app(cfg)).get("/api/v1/config")
    assert public.json() == {"url": cfg.url, "key": cfg.public_key}
    assert public.headers["cache-control"] == "no-store"


def test_identity():
    auth = Auth(cfg)
    private = ec.generate_private_key(ec.SECP256R1())
    auth.keys = SimpleNamespace(
        get_signing_key_from_jwt=lambda _: SimpleNamespace(key=private.public_key())
    )
    claims = {
        "aud": "authenticated",
        "iss": auth.issuer,
        "app_metadata": {"provider": "google"},
        "iat": int(time.time()),
        "exp": int(time.time()) + 120,
        "role": "authenticated",
        "is_anonymous": False,
        "sub": str(user.id),
        "session_id": str(user.session),
    }

    def verify(**changes):
        token = jwt.encode(
            {**claims, **changes},
            private,
            algorithm="ES256",
            headers={"kid": "fixture"},
        )
        return auth.verify(token)

    assert verify() == user
    for code, change in [
        (403, {"app_metadata": {"provider": "email"}}),
        (403, {"is_anonymous": True}),
        (401, {"exp": 1}),
        (401, {"iss": "elsewhere"}),
        (401, {"aud": "other"}),
    ]:
        with pytest.raises(Problem) as error:
            verify(**change)
        assert error.value.status == code
    auth.keys = MagicMock()
    auth.keys.get_signing_key_from_jwt.side_effect = (
        jwt.exceptions.PyJWKClientConnectionError()
    )
    with pytest.raises(Problem) as unavailable:
        verify()
    assert unavailable.value.status == 503


def mock_store():
    store = MagicMock()
    store.owned.side_effect = lambda u: nullcontext()
    return store


def test_no_spend():
    store = mock_store()
    checks = Probes(cfg, store)
    with pytest.raises(Problem, match="disabled"):
        checks.run(User(uuid4(), uuid4()), uuid4(), "105b")
    with pytest.raises(Problem, match="Bulbul"):
        checks.run(user, uuid4(), "saaras")
    for value in ("", "0", "-1", "nan", "0.0000001"):
        with pytest.raises(Problem):
            units(value)
    assert units("0.005") == 5000
    store.reserve.assert_not_called()


def test_all_responses_simulated():
    store = mock_store()
    clip = BytesIO()
    with wave.open(clip, "wb") as audio:
        audio.setparams((1, 2, 16000, 1600, "NONE", ""))
        audio.writeframes(bytes(3200))
    job = str(uuid4())

    def respond(req):
        assert req.headers["api-subscription-key"] == cfg.sarvam_key
        path = req.url.path
        if path == "/v2/chat/completions":
            result = {"question": "What should you test?", "passage_id": "eval-p1-b1"}
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": json.dumps(result)}}],
                    "usage": {"total_tokens": 17, "sensitive": "redacted"},
                },
            )
        if path == "/v2/systemone":
            return httpx.Response(
                200, json={"answers": {"application": {"choice": "2"}}}
            )
        if path == "/text-to-speech":
            return httpx.Response(
                200, json={"audios": [base64.b64encode(clip.getvalue()).decode()]}
            )
        if path == "/speech-to-text":
            assert clip.getvalue() in req.read()
            return httpx.Response(200, json={"transcript": "A question"})
        if path.endswith("/parse"):
            assert b"%PDF" in req.read()
            return httpx.Response(200, json={"job_id": job})
        if path.endswith("/status"):
            return httpx.Response(200, json={"status": "completed"})
        assert path.endswith(job + "/results")
        page = {"page_num": 1, "blocks": [{"block_id": "p1-b1", "text": SENTENCE}]}
        return httpx.Response(
            200, json={"status": "completed", "documents": [{"pages": [page]}]}
        )

    checks = Probes(cfg, store, httpx.MockTransport(respond))
    for service in cfg.bounds:
        result = checks.run(user, uuid4(), service)
        assert result.status == "ok", result
    assert store.finish.call_args_list[0].args[-1] == {"total_tokens": 17}
    assert store.reserve.call_count == store.finish.call_count == 5


@pytest.mark.parametrize(
    "case,status",
    [
        ("timeout", "unknown"),
        ("wrong-source", "failed"),
        ("malformed", "failed"),
        ("denied", "failed"),
    ],
)
def test_failed_probes(case, status):
    store = mock_store()

    def respond(req):
        if case == "timeout":
            raise httpx.ReadTimeout("secret")
        if case == "denied":
            return httpx.Response(403, text="secret")
        if case == "malformed":
            return httpx.Response(200, text="secret")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"question": "secret", "passage_id": "invalid"}
                            )
                        }
                    }
                ]
            },
        )

    result = Probes(cfg, store, httpx.MockTransport(respond)).run(user, uuid4(), "105b")
    assert result.status == status and "secret" not in result.detail
    store.reserve.assert_called_once()
    store.finish.assert_called_once()
