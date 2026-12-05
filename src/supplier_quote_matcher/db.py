"""Postgres access: schema, catalogue loading, and the hold-out contract.

Only LIVE catalogue rows are loaded. Held-out rows -- the `absent` class of
the evaluation set -- must never reach this database. A row that is not
present cannot be returned by any query, however carelessly written, which
makes the hold-out structurally guaranteed instead of conditionally correct.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path

import psycopg

from .config import Settings
from .generate import load_catalogue

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_SQL = PROJECT_ROOT / "sql" / "001_schema.sql"
MANIFEST = PROJECT_ROOT / "data" / "generated" / "manifest.json"


def dsn(settings: Settings | None = None) -> str:
    """Build a libpq connection string from Settings.

    The password is a SecretStr, so it must be unwrapped explicitly. That
    friction is the point: a SecretStr will not be printed or logged by
    accident.
    """
    s = settings or Settings()
    return (
        f"host={s.postgres_host} port={s.postgres_port} "
        f"dbname={s.postgres_db} user={s.postgres_user} "
        f"password={s.postgres_password.get_secret_value()}"
    )


@contextmanager
def connect(settings: Settings | None = None):
    with psycopg.connect(dsn(settings)) as conn:
        yield conn


def apply_schema(conn) -> None:
    conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))
    conn.commit()


def held_out_codes() -> set[str]:
    """Read the hold-out list from the generator's manifest.

    Read, never recompute. Recomputing the split here would let the index and
    the evaluation set drift apart if either seed or split logic ever changed,
    and the symptom would be silently inflated recall.
    """
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return set(manifest["held_out_codes"])


def load_live_catalogue(conn) -> int:
    """Upsert every live catalogue row. Returns the number of rows loaded.

    Upsert rather than truncate-and-reload: `embedding` references `catalogue`
    with ON DELETE CASCADE, so truncating would destroy the embeddings, which
    are the only artifact here that costs money to rebuild.
    """
    df = load_catalogue()
    held = held_out_codes()
    live = df[~df["code"].isin(held)]

    rows = [
        (r.code, r.product_name, r.brands or None, r.categories or None)
        for r in live.itertuples()
    ]

    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO catalogue (code, product_name, brands, categories)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (code) DO UPDATE SET
                product_name = EXCLUDED.product_name,
                brands       = EXCLUDED.brands,
                categories   = EXCLUDED.categories
            """,
            rows,
        )
    conn.commit()

    verify_holdout(conn, expected=len(rows))
    return len(rows)


def verify_holdout(conn, expected: int | None = None) -> None:
    """Assert the hold-out contract. Cheap, and it fails loudly.

    If a held-out row ever reaches the index, every `absent` line in the
    evaluation set becomes findable, precision becomes unmeasurable, and
    nothing in the output would indicate a problem -- the numbers would simply
    be better than the truth.
    """
    held = held_out_codes()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM catalogue WHERE code = ANY(%s)", (list(held),)
        )
        leaked = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM catalogue")
        total = cur.fetchone()[0]

    if leaked:
        raise AssertionError(f"{leaked} held-out codes present in catalogue")
    if expected is not None and total != expected:
        raise AssertionError(f"catalogue holds {total} rows, expected {expected}")
