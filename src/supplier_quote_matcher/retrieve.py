"""Retrieval: find candidate catalogue codes for a quote line.

Two paths, deliberately separable:

  * `exact_ref`  -- the supplier cited a reference that is a catalogue code.
                    Deterministic, free, exact.
  * `vector`     -- cosine similarity over the embedded désignation.

Production runs them as a cascade (cheap and exact first). The decision-010
experiment runs the vector path alone, because mixing them in would score
every correctly-referenced line at 1.0 and tell us nothing about the
representations under test.
"""

from __future__ import annotations

from dataclasses import dataclass

from openai import OpenAI

EMBED_BATCH = 256


@dataclass(frozen=True)
class Candidate:
    code: str
    similarity: float
    path: str  # "exact_ref" | "vector"


def _as_list(v) -> list[float]:
    """pgvector's loader returns a Vector object, not a list.

    The write path accepts a plain list (assignment cast); the read path
    hands back pgvector.Vector, which is not iterable. Normalise here so the
    rest of the module only ever sees lists.
    """
    return v.to_list() if hasattr(v, "to_list") else list(v)


def embed_queries(
    conn, texts: list[str], client: OpenAI, model: str
) -> dict[str, list[float]]:
    """Return {text: vector} for every text, embedding only what is missing.

    Deduplicates first: the same désignation can appear on several lines, and
    there is no reason to pay for it twice or to let two identical queries
    receive two slightly different vectors.
    """
    unique = sorted(set(texts))

    with conn.cursor() as cur:
        cur.execute(
            "SELECT text, vec FROM query_embedding WHERE model = %s AND text = ANY(%s)",
            (model, unique),
        )
        cached = {t: _as_list(v) for t, v in cur.fetchall()}

    missing = [t for t in unique if t not in cached]
    for i in range(0, len(missing), EMBED_BATCH):
        batch = missing[i : i + EMBED_BATCH]
        response = client.embeddings.create(model=model, input=batch)
        vectors = [d.embedding for d in sorted(response.data, key=lambda d: d.index)]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO query_embedding (text, model, vec) VALUES (%s, %s, %s) "
                "ON CONFLICT (text, model) DO NOTHING",
                [(t, model, v) for t, v in zip(batch, vectors, strict=True)],
            )
        conn.commit()
        cached.update(dict(zip(batch, vectors, strict=True)))

    return cached


def lookup_exact_ref(conn, ref: str) -> Candidate | None:
    """Exact match on the cited reference.

    Runs before any validation: a handful of catalogue codes are internal
    retailer numbers that are not well-formed barcodes, and validating first
    would reject a reference that is genuinely correct.
    """
    if not ref:
        return None
    with conn.cursor() as cur:
        cur.execute("SELECT code FROM catalogue WHERE code = %s", (ref,))
        row = cur.fetchone()
    return Candidate(row[0], 1.0, "exact_ref") if row else None


def search_vector(
    conn, qvec: list[float], variant: str, model: str, k: int = 10
) -> list[Candidate]:
    """Top-k catalogue rows by cosine similarity, within one representation.

    The ::vector cast is required. psycopg sends a plain Python list as an
    array type; Postgres accepts that on INSERT into a vector column via an
    assignment cast, but `<=>` is operator resolution, where no such implicit
    conversion applies. Without the cast this raises "operator does not
    exist". Passing a numpy array or pgvector.Vector would also work.

    Ordered by distance rather than by the derived similarity: the two are
    monotonically related, but the distance form is what an ANN index would
    be able to use later.

    Exact ties are broken by code, inside the SQL and before LIMIT. Twins
    (identical text) have identical vectors and tie exactly, and Postgres
    does not order ties deterministically, so without `code` a tie straddling
    the LIMIT could change which rows come back at all.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT code, 1 - (vec <=> %s::vector) AS similarity
            FROM embedding
            WHERE variant = %s AND model = %s
            ORDER BY vec <=> %s::vector, code
            LIMIT %s
            """,
            (qvec, variant, model, qvec, k),
        )
        return [Candidate(code, float(sim), "vector") for code, sim in cur.fetchall()]


def retrieve(
    conn,
    ref: str,
    designation: str,
    qvec: list[float],
    variant: str,
    model: str,
    k: int = 10,
    use_reference: bool = True,
) -> list[Candidate]:
    """One line in, ranked candidates out.

    With use_reference=True this is the production cascade: a correctly cited
    code short-circuits everything. With use_reference=False it is the vector
    path alone, which is what the representation experiment measures.
    """
    if use_reference:
        hit = lookup_exact_ref(conn, ref)
        if hit is not None:
            return [hit]
    return search_vector(conn, qvec, variant, model, k)
