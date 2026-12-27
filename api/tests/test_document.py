import base64
from io import BytesIO
from unittest.mock import MagicMock
from uuid import uuid4

import httpx
import pytest
from app.auth import User
from app.config import Settings
from app.domain.contracts import Problem
from app.providers.document import (
    DocumentProvider,
    parse_document_results,
    validate_document_upload,
)
from PIL import Image, ImageDraw

USER = User(uuid4(), uuid4())
CFG = Settings(
    "https://test.supabase.co",
    "sb_publishable_fake",
    "fake",
    sarvam_key="k",
    practice_document_bound="1.0",
)


def _sample_png(width: int = 200, height: int = 120) -> bytes:
    img = Image.new("RGB", (width, height), "white")
    ImageDraw.Draw(img).text((10, 20), "Overfitting test", fill="black")
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _sample_pdf(pages: int = 1) -> bytes:
    imgs = [Image.new("RGB", (200, 120), "white") for _ in range(pages)]
    buf = BytesIO()
    imgs[0].save(buf, format="PDF", save_all=True, append_images=imgs[1:])
    return buf.getvalue()


def test_validate_document_upload_guards():
    png_b64 = base64.b64encode(_sample_png()).decode("ascii")
    pdf_bytes, name = validate_document_upload(
        file_base64=png_b64,
        filename="notes.png",
        mime_type="image/png",
        source_type="image",
    )
    assert pdf_bytes.startswith(b"%PDF-") and name == "notes.pdf"

    pdf_b64 = base64.b64encode(_sample_pdf(1)).decode("ascii")
    raw, name2 = validate_document_upload(
        file_base64=pdf_b64,
        filename="../evil/lecture.pdf",
        mime_type="application/pdf",
        source_type="pdf",
    )
    assert raw.startswith(b"%PDF-") and name2 == "lecture.pdf"

    with pytest.raises(Problem) as exc:
        validate_document_upload(
            file_base64="bad!!!",
            filename="x.pdf",
            mime_type="application/pdf",
            source_type="pdf",
        )
    assert exc.value.status == 422

    with pytest.raises(Problem) as exc:
        validate_document_upload(
            file_base64=base64.b64encode(b"not a pdf" * 20).decode("ascii"),
            filename="fake.pdf",
            mime_type="application/pdf",
            source_type="pdf",
        )
    assert exc.value.status == 422

    too_many = base64.b64encode(_sample_pdf(6)).decode("ascii")
    with pytest.raises(Problem) as exc:
        validate_document_upload(
            file_base64=too_many,
            filename="big.pdf",
            mime_type="application/pdf",
            source_type="pdf",
        )
    assert exc.value.status == 422 and "5 pages" in exc.value.message

    tiny_img = base64.b64encode(_sample_png(20, 20)).decode("ascii")
    with pytest.raises(Problem) as exc:
        validate_document_upload(
            file_base64=tiny_img,
            filename="tiny.png",
            mime_type="image/png",
            source_type="image",
        )
    assert exc.value.status == 422

    oversized = base64.b64encode(b"x" * 8_000_001).decode("ascii")
    with pytest.raises(Problem) as exc:
        validate_document_upload(
            file_base64=oversized,
            filename="huge.pdf",
            mime_type="application/pdf",
            source_type="pdf",
        )
    assert exc.value.status == 413


def test_parse_document_results_states():
    ok = parse_document_results(
        {
            "status": "completed",
            "documents": [
                {
                    "partial": False,
                    "pages": [
                        {
                            "page_num": 1,
                            "blocks": [{"block_id": "b1", "text": "Use unseen data."}],
                        }
                    ],
                }
            ],
        },
        "pdf",
    )
    assert ok.state == "ready" and ok.partial is False
    assert ok.blocks[0].ref_code == "doc-p1-b1"
    assert ok.blocks[0].location == "PDF · Page 1 · Block 1"

    partial = parse_document_results(
        {
            "status": "partially_completed",
            "documents": [
                {
                    "partial": True,
                    "pages": [
                        {
                            "page_num": 1,
                            "blocks": [{"block_id": "b1", "text": "Page one text."}],
                        },
                        {"page_num": 2, "blocks": []},
                    ],
                }
            ],
        },
        "image",
    )
    assert partial.state == "partial" and partial.partial is True
    assert partial.blocks[0].ref_code == "img-p1-b1"

    empty = parse_document_results(
        {
            "status": "completed",
            "documents": [{"pages": [{"page_num": 1, "blocks": []}]}],
        },
        "pdf",
    )
    assert empty.state == "failed" and empty.blocks == []


def test_live_document_submit_and_poll_lifecycle():
    job_id = str(uuid4())
    store = MagicMock()
    poll_step = {"n": 0}

    def respond(req: httpx.Request):
        if req.url.path == "/doc-ai/v1/job/parse":
            return httpx.Response(
                200, json={"job_id": job_id, "usage": {"pages": 1, "leak": "no"}}
            )
        if req.url.path.endswith("/status"):
            poll_step["n"] += 1
            if poll_step["n"] == 1:
                return httpx.Response(200, json={"status": "processing"})
            return httpx.Response(200, json={"status": "completed"})
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "documents": [
                    {
                        "partial": False,
                        "pages": [
                            {
                                "page_num": 1,
                                "blocks": [
                                    {
                                        "block_id": "p1b1",
                                        "text": "High training accuracy can reflect overfitting.",
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        )

    provider = DocumentProvider(CFG, store, httpx.MockTransport(respond))
    got_id = provider.submit_job(
        user=USER,
        request_id=uuid4(),
        mode="live",
        source_type="pdf",
        pdf_bytes=_sample_pdf(1),
        safe_filename="notes.pdf",
    )
    assert got_id == job_id
    assert store.reserve.call_count == 1
    assert store.finish.call_args.args[4] == {"pages": 1}

    p1 = provider.poll_job(mode="live", source_type="pdf", provider_job_id=job_id)
    assert p1.state == "pending"
    p2 = provider.poll_job(mode="live", source_type="pdf", provider_job_id=job_id)
    assert p2.state == "ready" and "overfitting" in p2.blocks[0].text.lower()

    # Timeout on submit preserves unknown outcome
    store2 = MagicMock()

    def timeout_respond(req: httpx.Request):
        raise httpx.ReadTimeout("timeout")

    p_to = DocumentProvider(CFG, store2, httpx.MockTransport(timeout_respond))
    with pytest.raises(Problem) as exc:
        p_to.submit_job(
            user=USER,
            request_id=uuid4(),
            mode="live",
            source_type="pdf",
            pdf_bytes=_sample_pdf(1),
            safe_filename="notes.pdf",
        )
    assert exc.value.status == 504
    assert store2.finish.call_args.args[2] == "unknown"
