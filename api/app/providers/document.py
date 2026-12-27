"""Document AI adapter: PDF & image upload, strict in-memory validation, polling, and simulated fixtures.

Uploaded bytes are strictly transient (kept in memory only during validation and submission
to Sarvam Document AI; never written to disk, database tables, replay caches, or logs).
"""

import base64
import binascii
import re
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal
from uuid import UUID

import httpx
from PIL import Image, UnidentifiedImageError

from app.domain.contracts import Mode, Problem, SourceBlockView
from app.providers.sarvam import units

MAX_DOC_BYTES = 8_000_000
MIN_PDF_BYTES = 100
MAX_PDF_PAGES = 5
MIN_IMAGE_DIM = 64
MAX_IMAGE_PIXELS = 25_000_000
MAX_BLOCK_TEXT = 8000
DOC_TIMEOUT_SECONDS = 30

ALLOWED_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/jpg"})
USAGE_KEYS = ("pages", "page_count", "input_tokens", "output_tokens", "total_tokens")

SAMPLE_EXTRACTED_TEXT = (
    "High training accuracy can reflect overfitting. "
    "Evaluate generalization on independent labeled examples that the model has never seen. "
    "Keep validation separate from final testing and never tune hyperparameters on the final test set."
)


def _safe_filename(name: str, fallback: str) -> str:
    leaf = PureWindowsPath(PurePosixPath(name).name).name
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", leaf).strip()
    return (cleaned[:120] or fallback).strip()


def _safe_usage(data: dict) -> dict:
    raw = data.get("usage")
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if k in USAGE_KEYS and type(v) in (int, float) and 0 <= v < 10**12
    }


def validate_document_upload(
    *,
    file_base64: str,
    filename: str,
    mime_type: str,
    source_type: Literal["pdf", "image"],
) -> tuple[bytes, str]:
    """Validate PDF or image strictly in memory and return PDF bytes ready for Document AI."""
    try:
        raw = base64.b64decode(file_base64, validate=True)
    except (binascii.Error, ValueError):
        raise Problem(
            422,
            "Uploaded file data was invalid. Choose another file or paste your notes.",
        ) from None
    if len(raw) > MAX_DOC_BYTES:
        raise Problem(
            413,
            "Files are limited to 8 MB. Upload a shorter note or paste the text directly.",
        )
    norm_mime = mime_type.split(";", 1)[0].strip().lower()
    safe_name = _safe_filename(
        filename, "notes.pdf" if source_type == "pdf" else "notes.png"
    )

    if source_type == "pdf":
        if norm_mime != "application/pdf":
            raise Problem(
                422,
                "Unsupported PDF file type. Select a .pdf file, clear PNG/JPEG image, or paste your notes.",
            )
        if len(raw) < MIN_PDF_BYTES or not raw.startswith(b"%PDF-"):
            raise Problem(
                422,
                "This file does not look like a valid PDF. Try another file or paste your notes.",
            )
        page_hits = len(re.findall(rb"/Type\s*/Page(?![sA-Za-z])", raw))
        if page_hits > MAX_PDF_PAGES:
            raise Problem(
                422,
                f"PDFs are limited to {MAX_PDF_PAGES} pages per upload. Export a shorter excerpt or paste the text.",
            )
        if not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"
        return raw, safe_name

    if norm_mime not in ALLOWED_IMAGE_MIMES:
        raise Problem(
            422,
            "Unsupported image format. Upload a clear PNG or JPEG image, a short PDF, or paste your notes.",
        )
    try:
        with Image.open(BytesIO(raw)) as img:
            if img.format not in ("PNG", "JPEG"):
                raise ValueError("unsupported format")
            width, height = img.size
            if width < MIN_IMAGE_DIM or height < MIN_IMAGE_DIM:
                raise Problem(
                    422,
                    "This image is too small to read reliably. Upload a clearer photo or paste your notes.",
                )
            if width * height > MAX_IMAGE_PIXELS:
                raise Problem(
                    422,
                    "This image resolution is too large. Resize it or paste your notes.",
                )
            rgb = img.convert("RGB")
            buf = BytesIO()
            rgb.save(buf, format="PDF", resolution=150)
            pdf_bytes = buf.getvalue()
    except Problem:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise Problem(
            422,
            "Could not read this image file. Upload a clear PNG/JPEG or paste your notes.",
        ) from None
    stem = safe_name.rsplit(".", 1)[0] or "notes"
    return pdf_bytes, f"{stem}.pdf"


@dataclass(frozen=True)
class PollOutcome:
    state: Literal["pending", "ready", "partial", "failed"]
    blocks: list[SourceBlockView]
    page_count: int | None = None
    partial: bool = False
    error: str | None = None


def parse_document_results(
    data: dict,
    source_type: Literal["pdf", "image"],
) -> PollOutcome:
    """Normalize Sarvam Document AI results into safe page/block references."""
    prefix = "img" if source_type == "image" else "doc"
    kind_label = "Image" if source_type == "image" else "PDF"
    top_status = str(data.get("status") or "").lower()
    docs = data.get("documents") or []
    if not isinstance(docs, list) or not docs:
        return PollOutcome(
            state="failed",
            blocks=[],
            page_count=0,
            partial=False,
            error="No readable pages were extracted from this file. Paste your notes instead.",
        )
    doc = docs[0]
    pages = doc.get("pages") or []
    if not isinstance(pages, list) or not pages:
        return PollOutcome(
            state="failed",
            blocks=[],
            page_count=0,
            partial=False,
            error="No readable text pages were found. Try a clearer scan or paste your notes.",
        )

    blocks: list[SourceBlockView] = []
    empty_pages = 0
    for page in pages[:MAX_PDF_PAGES]:
        page_num = int(page.get("page_num") or 1)
        page_blocks = page.get("blocks") or []
        found_on_page = 0
        for b in page_blocks:
            raw_text = str(b.get("text") or "")
            cleaned = " ".join(raw_text.split()).strip()
            if not cleaned:
                continue
            found_on_page += 1
            raw_bid = re.sub(
                r"[^A-Za-z0-9_-]+", "", str(b.get("block_id") or found_on_page)
            )
            block_id = raw_bid[:24] or str(found_on_page)
            blocks.append(
                SourceBlockView(
                    ref_code=f"{prefix}-p{page_num}-b{found_on_page}",
                    page_num=page_num,
                    block_id=block_id,
                    location=f"{kind_label} · Page {page_num} · Block {found_on_page}",
                    text=cleaned[:MAX_BLOCK_TEXT],
                )
            )
        if found_on_page == 0:
            empty_pages += 1

    if not blocks:
        return PollOutcome(
            state="failed",
            blocks=[],
            page_count=len(pages),
            partial=False,
            error="No readable text could be extracted from this scan. Paste your notes below to continue.",
        )

    is_partial = bool(
        top_status == "partially_completed"
        or doc.get("partial")
        or empty_pages > 0
        or len(pages) > MAX_PDF_PAGES
    )
    warning = (
        "Some pages could not be fully read or had no text. Review the extracted blocks carefully or paste missing text."
        if is_partial
        else None
    )
    return PollOutcome(
        state="partial" if is_partial else "ready",
        blocks=blocks,
        page_count=len(pages),
        partial=is_partial,
        error=warning,
    )


class DocumentProvider:
    def __init__(self, settings, store, transport=None):
        self.cfg = settings
        self.store = store
        self.transport = transport

    @property
    def ready(self) -> bool:
        if not self.cfg.sarvam_key:
            return False
        try:
            units(self.cfg.practice_document_bound)
            return True
        except Problem:
            return False

    def _cost(self) -> int:
        if not self.cfg.sarvam_key:
            raise Problem(503, "Sarvam access is missing. Configure SARVAM_API_KEY.")
        try:
            return units(self.cfg.practice_document_bound)
        except Problem:
            raise Problem(
                503,
                "Set a verified PRACTICE_MAX_DOCUMENT credit limit before uploading live files.",
            ) from None

    def submit_job(
        self,
        *,
        user,
        request_id: UUID,
        mode: Mode,
        source_type: Literal["pdf", "image"],
        pdf_bytes: bytes,
        safe_filename: str,
    ) -> str:
        """Submit validated PDF bytes to Document AI and return a private job ID string."""
        try:
            if mode == "simulated":
                low = safe_filename.lower()
                if "badscan" in low or "empty" in low:
                    return f"sim-failed:{source_type}"
                if "partial" in low:
                    return f"sim-partial:{source_type}"
                return f"sim-ok:{source_type}"

            cost = self._cost()
            self.store.reserve(user, request_id, "document", cost)
            started = time.monotonic()
            usage: dict = {}
            outcome = "unknown"
            job_id: str | None = None
            err_status = 502
            err_msg = "Document upload failed. You can paste your notes instead."
            try:
                with httpx.Client(
                    base_url="https://api.sarvam.ai",
                    timeout=DOC_TIMEOUT_SECONDS,
                    transport=self.transport,
                    headers={"api-subscription-key": self.cfg.sarvam_key},
                ) as client:
                    data = (
                        client.post(
                            "/doc-ai/v1/job/parse",
                            files={
                                "file": (safe_filename, pdf_bytes, "application/pdf")
                            },
                            data={"output_format": "json"},
                        )
                        .raise_for_status()
                        .json()
                    )
                usage = _safe_usage(data)
                job_id = str(UUID(str(data["job_id"])))
                outcome = "ok"
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                outcome = "failed" if 400 <= code < 500 else "unknown"
                err_status = 502 if code >= 500 else 503
                err_msg = f"Document AI returned HTTP {code}. Paste your notes to continue right away."
            except (TimeoutError, httpx.RequestError):
                err_status = 504
                err_msg = "Document AI timed out or was unreachable. You can paste your notes instead."
            except (ValueError, KeyError, TypeError, AttributeError):
                outcome = "failed"
                err_status = 502
                err_msg = "Document AI returned an unexpected response. Paste your notes instead."
            elapsed_ms = round((time.monotonic() - started) * 1000)
            self.store.finish(user, request_id, outcome, elapsed_ms, usage)
            if job_id is None:
                raise Problem(err_status, err_msg)
            return job_id
        finally:
            pdf_bytes = b""

    def poll_job(
        self,
        *,
        mode: Mode,
        source_type: Literal["pdf", "image"],
        provider_job_id: str,
    ) -> PollOutcome:
        if mode == "simulated" or provider_job_id.startswith("sim-"):
            prefix = "img" if source_type == "image" else "doc"
            kind_label = "Image" if source_type == "image" else "PDF"
            if provider_job_id.startswith("sim-failed:"):
                return PollOutcome(
                    state="failed",
                    blocks=[],
                    page_count=1,
                    partial=False,
                    error="Simulated bad scan: no readable text extracted. Paste your notes below.",
                )
            if provider_job_id.startswith("sim-partial:"):
                return PollOutcome(
                    state="partial",
                    blocks=[
                        SourceBlockView(
                            ref_code=f"{prefix}-p1-b1",
                            page_num=1,
                            block_id="b1",
                            location=f"{kind_label} · Page 1 · Block 1",
                            text=SAMPLE_EXTRACTED_TEXT,
                        )
                    ],
                    page_count=2,
                    partial=True,
                    error="Simulated partial extraction: Page 2 could not be read. Review Page 1 or paste missing text.",
                )
            return PollOutcome(
                state="ready",
                blocks=[
                    SourceBlockView(
                        ref_code=f"{prefix}-p1-b1",
                        page_num=1,
                        block_id="b1",
                        location=f"{kind_label} · Page 1 · Block 1",
                        text=SAMPLE_EXTRACTED_TEXT,
                    )
                ],
                page_count=1,
                partial=False,
            )

        if not self.cfg.sarvam_key:
            return PollOutcome(
                state="failed",
                blocks=[],
                error="Sarvam access is missing. Paste your notes instead.",
            )
        safe_job = str(UUID(provider_job_id))
        path = "/doc-ai/v1/job/" + safe_job
        try:
            with httpx.Client(
                base_url="https://api.sarvam.ai",
                timeout=DOC_TIMEOUT_SECONDS,
                transport=self.transport,
                headers={"api-subscription-key": self.cfg.sarvam_key},
            ) as client:
                status_data = client.get(path + "/status").raise_for_status().json()
                state = str(status_data.get("status") or "").lower()
                if state in ("queued", "pending", "processing", "running"):
                    return PollOutcome(state="pending", blocks=[])
                if state in ("failed", "rejected"):
                    return PollOutcome(
                        state="failed",
                        blocks=[],
                        error="Document AI could not extract text from this file. Paste your notes below.",
                    )
                if state not in ("completed", "partially_completed"):
                    return PollOutcome(
                        state="failed",
                        blocks=[],
                        error="Document AI reported an unknown job status. Paste your notes below.",
                    )
                results = client.get(path + "/results").raise_for_status().json()
            return parse_document_results(results, source_type)
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            return PollOutcome(
                state="pending" if code >= 500 else "failed",
                blocks=[],
                error=(
                    None
                    if code >= 500
                    else f"Document AI returned HTTP {code}. Paste your notes to continue."
                ),
            )
        except (TimeoutError, httpx.RequestError):
            return PollOutcome(state="pending", blocks=[])
        except (ValueError, KeyError, TypeError, AttributeError):
            return PollOutcome(
                state="failed",
                blocks=[],
                error="Document AI returned an unexpected result format. Paste your notes below.",
            )
