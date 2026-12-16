"""HTTP API: one supplier-quote PDF in, one gate decision per line out.

The same pipeline as the batch run, per document: layout-mode text
(decision 015) -> extract_document (same model, prompt version, cache and
client limits) -> exact reference lookup and vector candidates -> decide()
with the barcode guard, at the stored operating point.

  * The threshold is read once, at startup, from eval/operating_point.json,
    and never recomputed. Startup fails if the file is missing or invalid, or
    was tuned for another variant, guard or embedding model.
  * Paid calls (an uncached extraction, uncached query texts) are refused
    unless API_ALLOW_PAID is true. A refusal returns 402 with the cost
    estimate, and no client is ever built.
  * /quotes needs X-API-Key, compared in constant time. /health, /docs and
    /openapi.json are open (the schema holds no secrets).
    The key is never printed or logged.
  * Synchronous, one single-page PDF per request. No OCR.

Run:  API_KEY=... uv run uvicorn supplier_quote_matcher.api:create_app --factory \\
          --host 127.0.0.1 --port 8000
 or:  API_KEY=... uv run python -m supplier_quote_matcher.api [--host H] [--port P]
      (binds 127.0.0.1:8000 by default; the Docker image passes --host 0.0.0.0)
"""

# No `from __future__ import annotations` here: FastAPI resolves string hints
# against module globals, so Security(api_key_header) inside create_app() is lost.
import argparse
import hmac
import io
import json
import math
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol

import openai
import psycopg
from fastapi import FastAPI, File, HTTPException, Request, Security, UploadFile
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict
from pypdf import PdfReader

from .config import ApiSettings
from .extract import (
    CACHE_DIR,
    PROMPT_VERSION,
    Cache,
    ExtractionFailed,
    PaidCallRefused,
    WireLine,
    chat_model_name,
    extract_document,
    layout_text,
    openai_client,
)
from .match import (
    AUTO,
    GUARD_K,
    HUMAN,
    OPERATING_POINT_FILE,
    VARIANT,
    CatalogueIndex,
    candidates_by_text,
    catalogue_index,
    match_lines,
    uncached_texts,
)
from .match import estimate as embedding_estimate
from .retrieve import Candidate

HOST = "127.0.0.1"
PORT = 8000
# Open routes. The schema holds no secrets; /docs sends the key via Authorize.
OPEN_PATHS = frozenset({"/health", "/docs", "/openapi.json"})
PDF_CONTENT_TYPES = frozenset({"application/pdf", "application/octet-stream"})
KEY_HEADER = "X-API-Key"


# --- operating point ---------------------------------------------------------


class OperatingPointError(Exception):
    """eval/operating_point.json is missing, invalid, or for another setup."""


class StoredOperatingPoint(BaseModel):
    """The fields the API relies on. Strict: a threshold stored as a string
    is an error, not something to convert."""

    model_config = ConfigDict(strict=True, extra="allow")

    target_precision: float
    threshold: float
    guard_k: int
    variant: str
    embedding_model: str


def load_operating_point(path: Path, embedding_model: str) -> StoredOperatingPoint:
    """Read, never recompute (only `match` reproduces it). Parsed with the same
    json module that wrote it, so the float is exactly the stored one."""
    try:
        op = StoredOperatingPoint.model_validate(
            json.loads(path.read_text(encoding="utf-8"))
        )
    except (OSError, ValueError) as e:  # ValidationError is a ValueError
        raise OperatingPointError(f"{path}: {e}") from e
    if not math.isfinite(op.threshold):
        raise OperatingPointError(f"{path}: threshold {op.threshold!r} is not finite")
    # The threshold was tuned for one variant, guard and model. Under another
    # one it would still produce routes, just wrong ones.
    for name, stored, current in (
        ("guard_k", op.guard_k, GUARD_K),
        ("variant", op.variant, VARIANT),
        ("embedding_model", op.embedding_model, embedding_model),
    ):
        if stored != current:
            raise OperatingPointError(
                f"{path}: {name} is {stored!r}, but the code uses {current!r}"
            )
    return op


# --- the database seam ---------------------------------------------------------


class Session(Protocol):
    def catalogue(self) -> tuple[CatalogueIndex, dict[str, str | None]]: ...
    def uncached(self, texts: list[str]) -> list[str]: ...
    def candidates(
        self, texts: list[str], client: Any
    ) -> dict[str, list[Candidate]]: ...


class Store(Protocol):
    def ping(self) -> None: ...
    def session(self) -> AbstractContextManager[Session]: ...


class PgSession:
    def __init__(self, conn, model: str):
        self.conn, self.model = conn, model

    def catalogue(self) -> tuple[CatalogueIndex, dict[str, str | None]]:
        index, rows = catalogue_index(self.conn)
        return index, {code: name for code, name, _ in rows}

    def uncached(self, texts: list[str]) -> list[str]:
        return uncached_texts(self.conn, texts, self.model)

    def candidates(self, texts: list[str], client: Any) -> dict[str, list[Candidate]]:
        return candidates_by_text(self.conn, texts, client, self.model)


class PgStore:
    def __init__(self, settings: ApiSettings):
        self.settings = settings

    def ping(self) -> None:
        from .db import connect

        with connect(self.settings, register=False) as conn:
            conn.execute("SELECT 1")

    @contextmanager
    def session(self) -> Iterator[PgSession]:
        from .db import connect, verify_embeddings, verify_holdout

        with connect(self.settings) as conn:
            # As in match.gather: the data contracts hold before any matching.
            verify_holdout(conn)
            verify_embeddings(conn)
            yield PgSession(conn, self.settings.embedding_model)


# --- response models -------------------------------------------------------------


class HeaderOut(BaseModel):
    quote_number: str
    date: str
    supplier: str


class OperatingPointOut(BaseModel):
    target: float
    threshold: float  # exactly as stored, never rounded


class CandidateOut(BaseModel):
    code: str
    name: str | None
    similarity: float


class LineOut(BaseModel):
    line_no: int
    description: str
    reference: str
    quantity: int
    unit: str
    unit_price: Decimal  # serialised as a JSON string: money is never a float
    line_total: Decimal
    route: Literal["auto", "human"]
    path: Literal["barcode", "vector"]
    reason: str | None  # null when auto
    matched_code: str | None  # set when auto
    matched_name: str | None
    barcode_code: str | None  # the catalogue code the reference names, if any
    margin: float | None
    candidates: list[CandidateOut]  # top 3 vector candidates


class SummaryOut(BaseModel):
    lines: int
    auto: int
    human: int
    unconvertible: int


class CostOut(BaseModel):
    extraction_cached: bool
    extraction_model: str
    prompt_version: str
    query_texts: int
    query_texts_embedded: int


class QuoteResponse(BaseModel):
    header: HeaderOut
    operating_point: OperatingPointOut
    lines: list[LineOut]
    unconvertible: list[WireLine]  # lines whose numbers could not be read; for a person
    summary: SummaryOut
    cost: CostOut


class PaidRefusal(BaseModel):
    detail: str
    needs: Literal["extraction", "embedding"]
    estimate: dict[str, Any]


class ErrorOut(BaseModel):
    detail: str


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unreachable"]
    operating_point: OperatingPointOut


# --- the app -----------------------------------------------------------------------


def read_single_page(data: bytes) -> str:
    """Layout text of a one-page PDF with a text layer, or an HTTP 422."""
    try:
        reader = PdfReader(io.BytesIO(data))
        encrypted = reader.is_encrypted
        pages = None if encrypted else len(reader.pages)
        text = layout_text(reader.pages[0]) if pages == 1 else ""
    except Exception as e:  # pypdf raises many types on malformed input
        raise HTTPException(422, f"unreadable PDF ({type(e).__name__})") from e
    if encrypted:
        raise HTTPException(422, "encrypted PDFs are not supported")
    if pages != 1:
        # read_texts() reads page 1 only; more pages would be dropped silently.
        raise HTTPException(
            422, f"only single-page quotes are supported ({pages} pages)"
        )
    if not text.strip():
        raise HTTPException(422, "no text layer (scanned PDF?); OCR is not supported")
    return text


def create_app(
    settings: ApiSettings | None = None,
    op_path: Path = OPERATING_POINT_FILE,
    store: Store | None = None,
    cache: Cache | None = None,
    make_client: Callable[[], Any] = openai_client,
) -> FastAPI:
    settings = settings or ApiSettings()
    op = load_operating_point(op_path, settings.embedding_model)
    store = store or PgStore(settings)
    cache = cache or Cache(CACHE_DIR)
    chat_model = chat_model_name()
    expected_key = settings.api_key.get_secret_value().encode()
    limit = settings.max_upload_mb * 1024 * 1024
    op_out = OperatingPointOut(target=op.target_precision, threshold=op.threshold)

    def key_ok(given: str | None) -> bool:
        return given is not None and hmac.compare_digest(given.encode(), expected_key)

    app = FastAPI(
        title="supplier-quote-matcher",
        description="Matches the lines of one supplier quote to the catalogue.",
        redoc_url=None,  # one docs page is enough
        swagger_ui_oauth2_redirect_url=None,  # no OAuth: the key goes via Authorize
    )
    api_key_header = APIKeyHeader(name=KEY_HEADER, auto_error=False)

    @app.middleware("http")
    async def require_key(request: Request, call_next):
        # Runs before the body is read: no upload is parsed without the key.
        if request.url.path not in OPEN_PATHS and not key_ok(
            request.headers.get(KEY_HEADER)
        ):
            return JSONResponse({"detail": "missing or invalid API key"}, 401)
        return await call_next(request)

    def refusal(needs: str, reason: str, estimate: dict[str, Any]) -> JSONResponse:
        body = PaidRefusal(
            detail=f"paid call refused: {reason}", needs=needs, estimate=estimate
        )
        return JSONResponse(body.model_dump(mode="json"), status_code=402)

    errors = {
        401: {"model": ErrorOut},
        402: {"model": PaidRefusal},
        413: {"model": ErrorOut},
        415: {"model": ErrorOut},
        422: {"model": ErrorOut},
        502: {"model": ErrorOut},
        503: {"model": ErrorOut},
    }

    @app.post("/quotes", response_model=QuoteResponse, responses=errors)
    def post_quote(
        file: Annotated[UploadFile, File(description="One single-page quote PDF.")],
        api_key: Annotated[str | None, Security(api_key_header)],  # documents it
    ):
        if not key_ok(api_key):  # the middleware already checked; belt and braces
            raise HTTPException(401, "missing or invalid API key")
        data = file.file.read(limit + 1)
        if len(data) > limit:
            raise HTTPException(413, f"upload exceeds {settings.max_upload_mb} MB")
        # The content type only filters; the %PDF- header decides.
        if file.content_type not in PDF_CONTENT_TYPES or not data.startswith(b"%PDF-"):
            raise HTTPException(
                415, "not a PDF (needs %PDF- and application/pdf or octet-stream)"
            )
        text = read_single_page(data)

        try:
            extracted, from_cache = extract_document(
                text, cache, chat_model, settings.api_allow_paid, make_client
            )
        except PaidCallRefused as e:
            return refusal("extraction", e.reason, e.estimate)
        except ExtractionFailed as e:
            raise HTTPException(422, f"extraction failed: {e}") from e
        except openai.APIError as e:
            raise HTTPException(
                502, f"extraction call failed ({type(e).__name__})"
            ) from e

        pairs = [(ln.rendered.ref, ln.rendered.designation) for ln in extracted.lines]
        texts = sorted({d for _, d in pairs})
        try:
            with store.session() as s:
                index, names = s.catalogue()
                missing = s.uncached(texts)
                client = None
                if missing:
                    if not settings.api_allow_paid:
                        return refusal(
                            "embedding",
                            f"{len(missing)} query texts not embedded; paid calls are off",
                            embedding_estimate(missing),
                        )
                    client = make_client()
                by_text = s.candidates(texts, client)
        except (psycopg.Error, AssertionError) as e:
            raise HTTPException(
                503, f"database unavailable or failed a check: {e}"
            ) from e
        except openai.APIError as e:
            raise HTTPException(
                502, f"embedding call failed ({type(e).__name__})"
            ) from e

        decisions = match_lines(pairs, op.threshold, index, by_text)
        lines = [
            LineOut(
                line_no=ln.line_no,
                description=ln.rendered.designation,
                reference=ln.rendered.ref,
                quantity=ln.rendered.quantity,
                unit=ln.rendered.unit,
                unit_price=ln.rendered.unit_price,
                line_total=ln.rendered.line_total,
                route=d.route,
                path=d.path,
                reason=d.reason,
                matched_code=d.approved_code,
                matched_name=None
                if d.approved_code is None
                else names.get(d.approved_code),
                barcode_code=d.barcode_code,
                margin=d.margin,
                candidates=[
                    CandidateOut(code=c, name=names.get(c), similarity=sim)
                    for c, sim in d.top3
                ],
            )
            for ln, d in zip(extracted.lines, decisions, strict=True)
        ]
        summary = SummaryOut(
            lines=len(lines) + len(extracted.unconvertible),
            auto=sum(ln.route == AUTO for ln in lines),
            human=sum(ln.route == HUMAN for ln in lines),
            unconvertible=len(extracted.unconvertible),
        )
        if summary.lines != summary.auto + summary.human + summary.unconvertible:
            raise AssertionError(f"summary does not add up: {summary}")
        return QuoteResponse(
            header=HeaderOut(
                quote_number=extracted.quote_number,
                date=extracted.date,
                supplier=extracted.supplier,
            ),
            operating_point=op_out,
            lines=lines,
            unconvertible=extracted.unconvertible,
            summary=summary,
            cost=CostOut(
                extraction_cached=from_cache,
                extraction_model=chat_model,
                prompt_version=PROMPT_VERSION,
                query_texts=len(texts),
                query_texts_embedded=len(missing),
            ),
        )

    @app.get("/health", response_model=HealthOut, responses={503: {"model": HealthOut}})
    def health():
        try:
            store.ping()
            database = "ok"
        except psycopg.Error:
            database = "unreachable"
        body = HealthOut(
            status="ok" if database == "ok" else "degraded",
            database=database,
            operating_point=op_out,
        )
        if database != "ok":
            return JSONResponse(body.model_dump(mode="json"), status_code=503)
        return body

    print(
        f"api: operating point from {op_path.name}: target {op.target_precision}, "
        f"threshold {op.threshold!r}; paid calls "
        f"{'ALLOWED' if settings.api_allow_paid else 'refused'}; "
        f"max upload {settings.max_upload_mb} MB; extraction model {chat_model}"
    )
    return app


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """The bind address is an argument, not a setting, so no .env line can
    widen a host run. The Docker image passes --host 0.0.0.0 in its CMD."""
    ap = argparse.ArgumentParser(prog="python -m supplier_quote_matcher.api")
    ap.add_argument("--host", default=HOST, help=f"bind address (default {HOST})")
    ap.add_argument("--port", type=int, default=PORT, help=f"default {PORT}")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    args = parse_args(argv)
    app = create_app()
    print(
        f"api: serving on http://{args.host}:{args.port} "
        "(key required except /health, /docs, /openapi.json)"
    )
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
