"""Fixed readiness checks only. No user-supplied prompts, files or recording."""

import base64
import json
import re
import time
import wave
from io import BytesIO
from typing import Literal
from uuid import UUID

import httpx
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field

from app.config import ROOT
from app.domain.contracts import ProbeResult, Problem

SENTENCE = "High training accuracy can reflect overfitting."
QUESTION = "How would you test a model on unseen data?"


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=4, max_length=500)
    passage_id: Literal["eval-p1-b1"]


def sample_pdf():
    page = Image.new("RGB", (1240, 1754), "white")
    ImageDraw.Draw(page).text(
        (100, 145), SENTENCE, font=ImageFont.load_default(size=40), fill="black"
    )
    buf = BytesIO()
    page.save(buf, format="PDF", resolution=150)
    return buf.getvalue()


def check_document(client):
    job = (
        client.post(
            "/doc-ai/v1/job/parse",
            files={"file": ("sample.pdf", sample_pdf(), "application/pdf")},
            data={"output_format": "json"},
        )
        .raise_for_status()
        .json()
    )
    path = "/doc-ai/v1/job/" + str(UUID(job["job_id"]))
    for _ in range(20):
        state = client.get(path + "/status").raise_for_status().json()["status"]
        if state == "completed":
            break
        if state in ("failed", "rejected", "partially_completed"):
            raise ValueError()
        time.sleep(2)
    else:
        raise TimeoutError()
    data = client.get(path + "/results").raise_for_status().json()
    doc = data["documents"][0]
    page = doc["pages"][0]
    if (
        data["status"] != "completed"
        or doc.get("partial")
        or page["page_num"] != 1
        or not any(
            b["block_id"] and SENTENCE in " ".join(b["text"].split())
            for b in page["blocks"]
        )
    ):
        raise ValueError()
    return data, "Found the sample sentence on page one of the image-based PDF."


def dispatch(client, service, clip):
    data = json.loads((ROOT.parent / "fixtures" / "evaluation.json").read_text("utf-8"))
    if service == "105b":
        schema = {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "passage_id": {"type": "string"},
            },
            "required": ["question", "passage_id"],
            "additionalProperties": False,
        }
        body = (
            client.post(
                "/v2/chat/completions",
                json={
                    "model": "sarvam-105b",
                    "max_tokens": 2048,
                    "reasoning_effort": "none",
                    "messages": [
                        {
                            "role": "user",
                            "content": "Ask one question about this text. Return its exact id in passage_id. "
                            + json.dumps(data["passages"][0]),
                        }
                    ],
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "question",
                            "strict": True,
                            "schema": schema,
                        },
                    },
                },
            )
            .raise_for_status()
            .json()
        )
        result = Question.model_validate_json(body["choices"][0]["message"]["content"])
        return body, result.question + " · " + result.passage_id
    if service == "prism":
        body = (
            client.post(
                "/v2/systemone",
                json={
                    "model": "sarvam-prism",
                    "state": {"answer": data["cases"][2]["answer"]},
                    "questions": {
                        "application": {
                            "type": "choice",
                            "instructions": "Rate the application of independent model evaluation.",
                            "criteria": {
                                "0": "Reuses training data",
                                "1": "Vague suggestion to test",
                                "2": "Tests on independent labeled samples",
                                "unrated": "Insufficient evidence",
                            },
                        }
                    },
                },
            )
            .raise_for_status()
            .json()
        )
        choice = body["answers"]["application"]["choice"]
        if choice not in ("0", "1", "2", "unrated"):
            raise ValueError()
        return body, "Application label " + choice + " (fixture expects 2)."
    if service == "bulbul":
        body = (
            client.post(
                "/text-to-speech",
                json={
                    "model": "bulbul:v4-flash",
                    "language_code": "en-IN",
                    "speaker": "simran_en_customer",
                    "text": QUESTION,
                    "output_audio_codec": "wav",
                },
            )
            .raise_for_status()
            .json()
        )
        return body, QUESTION
    if service == "saaras":
        body = (
            client.post(
                "/speech-to-text",
                files={"file": ("question.wav", clip, "audio/wav")},
                data={
                    "model": "saaras:v4",
                    "mode": "codemix",
                    "language_code": "en-IN",
                },
            )
            .raise_for_status()
            .json()
        )
        transcript = body["transcript"].strip()
        if not transcript or len(transcript) > 2000:
            raise ValueError()
        return body, transcript
    return check_document(client)


def units(value):
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,6})?", value):
        raise Problem(503, "Set a verified maximum cost first.")
    whole, _, fraction = value.partition(".")
    bound = int(whole) * 1000000 + int(fraction.ljust(6, "0"))
    if bound <= 0:
        raise Problem(503, "A positive cost bound is required.")
    return bound


class Probes:
    def __init__(self, settings, store, transport=None):
        self.cfg = settings
        self.store = store
        self.transport = transport
        self.sample = None

    def enabled(self, user):
        return (
            self.cfg.environment == "development"
            and self.cfg.probes
            and str(user.id) == self.cfg.operator
        )

    def run(self, user, request_id, service):
        with self.store.owned(user):
            if not self.enabled(user):
                raise Problem(403, "Live checks are disabled for this account.")
            if not self.cfg.sarvam_key:
                raise Problem(
                    503, "Sarvam access is missing. Configure the server key."
                )
        cost = units(self.cfg.bounds.get(service, ""))
        clip = None
        if service == "saaras":
            sample = self.sample
            if not sample or sample[0] != user or time.monotonic() - sample[1] > 600:
                raise Problem(
                    409, "Run Bulbul first to produce the short synthetic clip."
                )
            clip = sample[2]
        self.store.reserve(user, request_id, service, cost)
        started = time.monotonic()
        usage = {}
        audio = None
        status = "unknown"
        try:
            with httpx.Client(
                base_url="https://api.sarvam.ai",
                timeout=20,
                transport=self.transport,
                headers={"api-subscription-key": self.cfg.sarvam_key},
            ) as client:
                data, detail = dispatch(client, service, clip)
            usage = {
                k: v
                for k, v in (data.get("usage") or {}).items()
                if k
                in (
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "input_tokens",
                    "output_tokens",
                    "pages",
                    "page_count",
                    "duration",
                    "characters",
                )
                and type(v) in (int, float)
                and 0 <= v < 10**12
            }
            if service == "bulbul":
                encoded = data["audios"][0]
                raw = base64.b64decode(encoded, validate=True)
                with wave.open(BytesIO(raw), "rb") as wav:
                    frames = wav.getnframes()
                    if (
                        not 0 < frames <= 30 * wav.getframerate()
                        or len(raw) > 4000000
                        or len(wav.readframes(frames))
                        != frames * wav.getsampwidth() * wav.getnchannels()
                    ):
                        raise ValueError()
                self.sample = (user, time.monotonic(), raw)
                audio = encoded
            status = "ok"
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            status = "failed" if 400 <= code < 500 else "unknown"
            detail = f"Provider HTTP {code}. Verify access and usage before retrying."
        except (TimeoutError, httpx.RequestError):
            detail = "Provider unreachable or timed out. Check usage before retrying."
        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            EOFError,
            wave.Error,
        ):
            status, detail = (
                "failed",
                "Unexpected provider response. Check the service contract.",
            )
        ms = round((time.monotonic() - started) * 1000)
        self.store.finish(user, request_id, status, ms, usage)
        with self.store.owned(user):
            return ProbeResult(
                service=service,
                status=status,
                elapsed_ms=ms,
                detail=detail,
                audio=audio,
            )
