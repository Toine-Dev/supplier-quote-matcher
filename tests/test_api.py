"""Tests for the HTTP API. No network, no database, no paid call.

The PDF is drawn here with ReportLab. Extraction runs for real against a
cache in tmp_path, pre-filled with a hand-written answer. The database is a
FakeStore with hand-written candidates. Any attempt to build an OpenAI client
fails the test. Expected values come from this file or from
eval/operating_point.json, never from the API's own output.
"""

import io
import json
import logging
import re
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from reportlab.pdfgen.canvas import Canvas

from supplier_quote_matcher.api import (
    OperatingPointError,
    QuoteResponse,
    create_app,
    load_operating_point,
)
from supplier_quote_matcher.config import ApiSettings
from supplier_quote_matcher.extract import Cache, chat_model_name, layout_text
from supplier_quote_matcher.match import OPERATING_POINT_FILE, CatalogueIndex
from supplier_quote_matcher.retrieve import Candidate

KEY = "test-key-not-a-secret"
OP_TEXT = OPERATING_POINT_FILE.read_text(encoding="utf-8")
STORED_THRESHOLD = json.loads(OP_TEXT)["threshold"]
STORED_THRESHOLD_TEXT = re.search(r'"threshold": ([^,\n]+)', OP_TEXT).group(1)


def pdf_bytes(pages: int = 1) -> bytes:
    buf = io.BytesIO()
    c = Canvas(buf)
    for p in range(pages):
        c.drawString(72, 750, f"DEVIS Q-TEST-0001 page {p + 1}")
        c.drawString(72, 730, "1  Compote pomme  10  carton  2.50  25.00")
        c.showPage()
    c.save()
    return buf.getvalue()


PDF = pdf_bytes()


def text_of(data: bytes) -> str:
    from pypdf import PdfReader

    return layout_text(PdfReader(io.BytesIO(data)).pages[0])


def wire_line(no, ref, designation, qty="10", pu="2.50", total="25.00"):
    return {
        "line_no": no,
        "ref": ref,
        "designation": designation,
        "quantity": qty,
        "unit": "carton",
        "unit_price": pu,
        "line_total": total,
    }


ANSWER = {
    "quote_number": "Q-TEST-0001",
    "date": "15/12/2026",
    "supplier": "Fournisseur Test",
    "lines": [
        wire_line("1", "", "Compote pomme"),  # vector, wide margin -> auto
        wire_line("2", "", "Biscuits sablés", "3", "1.10", "3.30"),  # low margin
        wire_line("3", "SKU-7", "Pâte à tartiner"),  # barcode agrees -> auto
        wire_line("4", "", "Thé vert", qty="deux"),  # unconvertible
    ],
}


def cands(*pairs):
    return [Candidate(c, s, "vector") for c, s in pairs]


CANDIDATES = {
    "Compote pomme": cands(("P1", 0.90), ("P2", 0.40), ("P3", 0.30)),
    "Biscuits sablés": cands(("B1", 0.80), ("B2", 0.79), ("B3", 0.70), ("B4", 0.6)),
    "Pâte à tartiner": cands(("SKU-7", 0.90), ("N2", 0.50), ("N3", 0.45)),
}
NAMES = {
    "P1": "Compote de pommes",
    "P2": "Compote poire",
    "P3": "Purée",
    "B1": "Sablés nature",
    "B2": "Sablés beurre",
    "B3": "Palets",
    "B4": "Galettes",
    "SKU-7": "Pâte à tartiner noisette",
    "N2": "Miel",
    "N3": "Confiture",
}


class FakeStore:
    def __init__(self, uncached=(), down=False):
        self._uncached = list(uncached)
        self.down = down
        self.sessions = 0
        self.candidate_calls = []

    def ping(self):
        if self.down:
            import psycopg

            raise psycopg.OperationalError("connection refused")

    @contextmanager
    def session(self):
        self.sessions += 1
        yield self

    def catalogue(self):
        return CatalogueIndex([(c, True) for c in NAMES]), dict(NAMES)

    def uncached(self, texts):
        return [t for t in texts if t in self._uncached]

    def candidates(self, texts, client):
        self.candidate_calls.append((tuple(texts), client))
        return {t: CANDIDATES[t] for t in texts}


def no_client():
    raise AssertionError("an OpenAI client was built: a paid call was attempted")


def settings(**kw):
    base = {"api_key": KEY, "openai_api_key": "x", "postgres_password": "x"}
    return ApiSettings(_env_file=None, **(base | kw))


def filled_cache(tmp_path, answer=ANSWER, data=PDF):
    cache = Cache(tmp_path / "cache")
    cache.put(
        chat_model_name(),
        text_of(data),
        {
            "response_model": "gpt-test",
            "content": json.dumps(answer, ensure_ascii=False),
            "refusal": None,
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )
    return cache


def client_for(tmp_path, store=None, cache=None, **kw):
    app = create_app(
        settings=settings(**kw),
        store=store or FakeStore(),
        cache=cache if cache is not None else filled_cache(tmp_path),
        make_client=no_client,
    )
    return TestClient(app)


def post(client, data=PDF, key=KEY, ctype="application/pdf"):
    headers = {} if key is None else {"X-API-Key": key}
    return client.post(
        "/quotes", files={"file": ("q.pdf", data, ctype)}, headers=headers
    )


# --- auth ----------------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "", "wrong", KEY + "x", KEY[:-1]])
def test_missing_or_wrong_key_is_401(tmp_path, key):
    store = FakeStore()
    r = post(client_for(tmp_path, store=store), key=key)
    assert r.status_code == 401
    assert KEY not in r.text
    assert store.sessions == 0


def test_docs_schema_and_health_are_open_quotes_is_not(tmp_path):
    c = client_for(tmp_path)
    for path in ("/docs", "/openapi.json", "/health"):
        assert c.get(path).status_code == 200, path
    assert post(c, key=None).status_code == 401
    # The docs page can call /quotes: the key is declared for Authorize.
    spec = c.get("/openapi.json").json()
    assert spec["paths"]["/quotes"]["post"]["security"] == [{"APIKeyHeader": []}]
    assert spec["components"]["securitySchemes"]["APIKeyHeader"] == {
        "type": "apiKey",
        "in": "header",
        "name": "X-API-Key",
    }


def test_key_never_reaches_the_logs(tmp_path, caplog, capsys):
    caplog.set_level(logging.DEBUG)  # every logger, every level
    r = post(client_for(tmp_path))
    assert r.status_code == 200
    out, err = capsys.readouterr()
    assert caplog.records  # something was logged, so the check can bite
    assert KEY not in caplog.text
    assert KEY not in out + err


# --- uploads -------------------------------------------------------------------


@pytest.mark.parametrize(
    "data,ctype",
    [
        (b"hello, not a pdf", "application/pdf"),  # content type lies
        (b" %PDF-1.4 leading space", "application/pdf"),
        (PDF, "text/plain"),  # a real PDF, wrong content type
        (b"hello, not a pdf", "application/octet-stream"),  # the header decides
    ],
)
def test_non_pdf_is_415(tmp_path, data, ctype):
    r = post(client_for(tmp_path), data=data, ctype=ctype)
    assert r.status_code == 415


def test_pdf_sent_as_octet_stream_is_accepted(tmp_path):
    r = post(client_for(tmp_path), ctype="application/octet-stream")
    assert r.status_code == 200, r.text


def test_oversized_upload_is_413(tmp_path):
    big = b"%PDF-" + b"0" * (1024 * 1024)  # 1 MiB + 5 bytes, limit 1 MiB
    r = post(client_for(tmp_path, max_upload_mb=1), data=big)
    assert r.status_code == 413


def test_upload_at_the_limit_is_not_413(tmp_path):
    exact = b"%PDF-" + b"0" * (1024 * 1024 - 5)  # exactly 1 MiB: not too big
    r = post(client_for(tmp_path, max_upload_mb=1), data=exact)
    assert r.status_code == 422  # unreadable PDF, but past the size check


def test_multi_page_pdf_is_422(tmp_path):
    r = post(client_for(tmp_path), data=pdf_bytes(pages=2))
    assert r.status_code == 422
    assert "single-page" in r.json()["detail"]


def test_pdf_without_text_is_422(tmp_path):
    buf = io.BytesIO()
    c = Canvas(buf)
    c.rect(100, 100, 50, 50)
    c.showPage()
    c.save()
    r = post(client_for(tmp_path), data=buf.getvalue())
    assert r.status_code == 422
    assert "OCR" in r.json()["detail"]


# --- happy path ------------------------------------------------------------------


def test_happy_path_returns_the_schema(tmp_path):
    r = post(client_for(tmp_path))
    assert r.status_code == 200, r.text
    body = QuoteResponse.model_validate(r.json())
    assert body.header.model_dump() == {
        "quote_number": "Q-TEST-0001",
        "date": "15/12/2026",
        "supplier": "Fournisseur Test",
    }
    assert body.summary.model_dump() == {
        "lines": 4,
        "auto": 2,
        "human": 1,
        "unconvertible": 1,
    }
    assert body.cost.extraction_cached is True
    assert (body.cost.query_texts, body.cost.query_texts_embedded) == (3, 0)
    assert [u.line_no for u in body.unconvertible] == ["4"]

    by_no = {ln.line_no: ln for ln in body.lines}
    one, three = by_no[1], by_no[3]
    assert (one.route, one.path, one.reason) == ("auto", "vector", None)
    assert (one.matched_code, one.matched_name) == ("P1", "Compote de pommes")
    assert (three.route, three.path, three.matched_code) == ("auto", "barcode", "SKU-7")
    # Money stays text on the wire: no float in the chain.
    raw_one = next(x for x in r.json()["lines"] if x["line_no"] == 1)
    assert (raw_one["unit_price"], raw_one["line_total"]) == ("2.50", "25.00")


def test_threshold_is_echoed_exactly_as_stored(tmp_path):
    r = post(client_for(tmp_path))
    assert r.json()["operating_point"]["threshold"] == STORED_THRESHOLD
    assert f'"threshold":{STORED_THRESHOLD_TEXT}' in r.text
    h = client_for(tmp_path).get("/health")
    assert h.json()["operating_point"]["threshold"] == STORED_THRESHOLD
    assert f'"threshold":{STORED_THRESHOLD_TEXT}' in h.text


def test_human_line_has_reason_and_three_candidates(tmp_path):
    r = post(client_for(tmp_path))
    two = next(x for x in r.json()["lines"] if x["line_no"] == 2)
    assert (two["route"], two["path"], two["reason"]) == (
        "human",
        "vector",
        "low margin",
    )
    assert (two["matched_code"], two["matched_name"]) == (None, None)
    assert [(c["code"], c["name"], c["similarity"]) for c in two["candidates"]] == [
        ("B1", "Sablés nature", 0.80),
        ("B2", "Sablés beurre", 0.79),
        ("B3", "Palets", 0.70),
    ]


# --- paid guard --------------------------------------------------------------------


def test_uncached_extraction_is_refused_and_calls_nothing(tmp_path):
    store = FakeStore()
    empty = Cache(tmp_path / "empty")
    r = post(client_for(tmp_path, store=store, cache=empty))
    assert r.status_code == 402
    body = r.json()
    assert body["needs"] == "extraction"
    assert body["estimate"]["calls"] == 1
    assert float(body["estimate"]["usd_upper_bound"]) > 0
    assert store.sessions == 0  # never reached the database
    assert not (tmp_path / "empty").exists()  # nothing cached


def test_uncached_query_text_is_refused_and_calls_nothing(tmp_path):
    store = FakeStore(uncached=["Biscuits sablés"])
    r = post(client_for(tmp_path, store=store))
    assert r.status_code == 402
    body = r.json()
    assert body["needs"] == "embedding"
    assert body["estimate"]["texts"] == 1
    assert store.candidate_calls == []  # never embedded or searched


def test_paid_calls_are_off_by_default():
    assert ApiSettings.model_fields["api_allow_paid"].default is False


# --- startup ---------------------------------------------------------------------


def test_settings_refuse_a_missing_or_empty_key(monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    with pytest.raises(ValidationError, match="api_key"):
        ApiSettings(_env_file=None, openai_api_key="x", postgres_password="x")
    monkeypatch.setenv("API_KEY", "")
    with pytest.raises(ValidationError, match="api_key"):
        ApiSettings(_env_file=None, openai_api_key="x", postgres_password="x")


def test_operating_point_is_read_exactly():
    op = load_operating_point(OPERATING_POINT_FILE, "text-embedding-3-small")
    assert op.threshold == STORED_THRESHOLD


@pytest.mark.parametrize(
    "change",
    [
        {"threshold": "0.2826180170550594"},  # a string, not a number
        {"threshold": None},
        {"threshold": float("nan")},
        {"variant": "A"},
        {"guard_k": 3},
        {"embedding_model": "text-embedding-3-large"},
    ],
)
def test_invalid_operating_point_refuses_startup(tmp_path, change):
    path = tmp_path / "op.json"
    path.write_text(json.dumps(json.loads(OP_TEXT) | change), encoding="utf-8")
    with pytest.raises(OperatingPointError):
        create_app(settings=settings(), op_path=path, store=FakeStore())


def test_missing_operating_point_refuses_startup(tmp_path):
    with pytest.raises(OperatingPointError):
        create_app(settings=settings(), op_path=tmp_path / "nope.json")


# --- health ----------------------------------------------------------------------


def test_health_reports_an_unreachable_database(tmp_path):
    r = client_for(tmp_path, store=FakeStore(down=True)).get("/health")
    assert r.status_code == 503
    assert r.json()["database"] == "unreachable"


def test_bind_host_defaults_to_loopback():
    """Host runs stay on 127.0.0.1; only the image's CMD asks for 0.0.0.0."""
    from supplier_quote_matcher.api import parse_args

    assert parse_args([]).host == "127.0.0.1"
    assert parse_args([]).port == 8000
    assert parse_args(["--host", "0.0.0.0"]).host == "0.0.0.0"
