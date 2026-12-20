"""Embed the catalogue under three text representations (decision 010).

Resumable by design: rows already embedded for a given (variant, model) are
skipped. Embeddings are the only artifact in this project that costs money to
rebuild, so a crash at row 2,000 must not re-pay for the first 1,999.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from openai import OpenAI

from .config import Settings
from .db import connect, verify_embeddings
from .extract import openai_client

# Price per million tokens, text-embedding-3-small, verified 2026-12-05.
# Kept here rather than inlined so a rate change is one edit with a date on it.
USD_PER_MTOK = 0.02

BATCH_SIZE = 256
SEP = " — "


def variant_text(
    product_name: str, brands: str | None, categories: str | None, variant: str
) -> str:
    """Build the string to embed.

    Empty fields are omitted rather than filled with a placeholder: a
    placeholder token ("marque inconnue") would inject meaningless signal into
    the 14.4% of rows with no brand and the 47.5% with no category.
    """
    parts = [product_name.strip()]
    if variant in ("B", "C") and brands and brands.strip():
        parts.append(brands.strip())
    if variant == "C" and categories and categories.strip():
        parts.append(categories.strip())
    return SEP.join(parts)


def rows_to_embed(conn, variant: str, model: str) -> list[tuple[str, str]]:
    """Catalogue rows that have no embedding yet for this (variant, model).

    The LEFT JOIN is what makes the script resumable. Re-running after a crash
    costs nothing for work already done.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.code, c.product_name, c.brands, c.categories
            FROM catalogue c
            LEFT JOIN embedding e
              ON e.code = c.code AND e.variant = %s AND e.model = %s
            WHERE e.code IS NULL
              AND c.product_name IS NOT NULL
              AND btrim(c.product_name) <> ''            ORDER BY c.code
            """,
            (variant, model),
        )
        rows = cur.fetchall()
    return [
        (code, variant_text(name, brands, cats, variant))
        for code, name, brands, cats in rows
    ]


@dataclass
class Usage:
    rows: int = 0
    tokens: int = 0
    requests: int = 0
    seconds: float = 0.0

    @property
    def usd(self) -> float:
        return self.tokens / 1_000_000 * USD_PER_MTOK

    def __str__(self) -> str:
        return (
            f"{self.rows} rows, {self.tokens:,} tokens, {self.requests} requests, "
            f"{self.seconds:.1f}s, ${self.usd:.4f}"
        )


def embed_variant(
    conn, variant: str, client: OpenAI, model: str, batch_size: int = BATCH_SIZE
) -> Usage:
    pending = rows_to_embed(conn, variant, model)
    usage = Usage()
    if not pending:
        return usage

    start = time.monotonic()
    for i in range(0, len(pending), batch_size):
        batch = pending[i : i + batch_size]
        texts = [t for _, t in batch]

        response = client.embeddings.create(model=model, input=texts)

        # Do not assume the API returns results in request order -- each item
        # carries its own index, so sort by it before zipping.
        vectors = [d.embedding for d in sorted(response.data, key=lambda d: d.index)]

        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO embedding (code, variant, model, source_text, vec)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (code, variant, model) DO NOTHING
                """,
                [
                    (code, variant, model, text, vec)
                    for (code, text), vec in zip(batch, vectors, strict=True)
                ],
            )
        conn.commit()

        usage.rows += len(batch)
        usage.requests += 1
        usage.tokens += response.usage.total_tokens
        print(f"  {variant}: {usage.rows}/{len(pending)}", end="\r", flush=True)

    usage.seconds = time.monotonic() - start
    print(f"  {variant}: {usage}          ")
    return usage


def main(variants: tuple[str, ...] = ("A", "B", "C")) -> None:
    settings = Settings()
    model = settings.embedding_model
    client = openai_client()  # 60 s timeout, 2 retries, as in the API

    total = Usage()
    with connect(settings) as conn:
        for variant in variants:
            u = embed_variant(conn, variant, client, model)
            total.rows += u.rows
            total.tokens += u.tokens
            total.requests += u.requests
            total.seconds += u.seconds

        with conn.cursor() as cur:
            cur.execute(
                "SELECT variant, count(*) FROM embedding WHERE model = %s "
                "GROUP BY variant ORDER BY variant",
                (model,),
            )
            counts = dict(cur.fetchall())

        print(f"\nmodel   : {model}")
        print(f"in db   : {counts}")
        print(f"this run: {total}")

        # After the prints, deliberately: an assertion that fires before the
        # diagnostics hands you the failure without the numbers that explain
        # it. Unconditional, also deliberately -- running a subset of variants
        # against an incomplete index should raise even when the subset was
        # intended, because an assertion with a condition attached is one that
        # can be skipped.
        verify_embeddings(conn)


if __name__ == "__main__":
    main()
