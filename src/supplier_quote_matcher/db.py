"""Postgres access: schema, catalogue loading, and the hold-out contract.

Only LIVE catalogue rows are loaded. Held-out rows -- the `absent` class of
the evaluation set -- must never reach this database. A row that is not
present cannot be returned by any query, however carelessly written, which
makes the hold-out structurally guaranteed instead of conditionally correct.

Catalogue membership is not the same as quote-source eligibility. Rows with no
`product_name` belong in `catalogue` -- a supplier can quote their barcode --
but they are excluded from `embedding`, because a bare brand name with no
product attached embeds to a vector near every query mentioning that brand and
would act as a decoy. They are also excluded from quote generation, which is
`generate.py`'s concern, not this module's. See decision 013.

This module reads data/raw/catalogue.parquet directly rather than going through
generate.load_catalogue(), which returns only quote-eligible rows. Keeping the
two readers separate means a change here cannot disturb the hold-out split, and
therefore cannot invalidate the evaluation set.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import psycopg
from pgvector.psycopg import register_vector

from .config import Settings

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SQL_DIR = PROJECT_ROOT / "sql"
MANIFEST = PROJECT_ROOT / "data" / "generated" / "manifest.json"
CATALOGUE_PARQUET = PROJECT_ROOT / "data" / "raw" / "catalogue.parquet"

CATALOGUE_COLUMNS = ["code", "product_name", "brands", "categories"]

# Row counts fixed by the source data, not by anything in this module. That
# independence is the point: an assertion whose expectation is derived from the
# loader's own filter confirms only that the loader did what it decided to do.
#
# EMBEDDABLE_ROWS = 3000 source - 292 held out - 77 blank designation.
# Audited 2026-12-07 against data/raw/catalogue.parquet. A catalogue rebuild
# (decision 007) changes all three and should fail these assertions until
# someone re-audits deliberately.
SOURCE_ROWS = 3000
EMBEDDABLE_ROWS = 2631
VARIANTS = 3  # A, B, C -- see sql/001_schema.sql
CONNECT_TIMEOUT_S = 5


def dsn(settings: Settings | None = None) -> str:
    """Build a libpq connection string from Settings.

    The password is a SecretStr, so it must be unwrapped explicitly. That
    friction is the point: a SecretStr will not be printed or logged by
    accident.

    connect_timeout: a server that accepts the connection but never answers
    would otherwise hang the caller (/health, the container health check)
    instead of failing (tests/test_db.py).
    """
    s = settings or Settings()
    return (
        f"host={s.postgres_host} port={s.postgres_port} "
        f"dbname={s.postgres_db} user={s.postgres_user} "
        f"password={s.postgres_password.get_secret_value()} "
        f"connect_timeout={CONNECT_TIMEOUT_S}"
    )


@contextmanager
def connect(settings: Settings | None = None, register: bool = True):
    """Open a connection, by default with pgvector's type adapters registered.

    register=False is for setting up the schema: register_vector() looks up the
    `vector` type, which an empty database does not have until
    sql/001_schema.sql has created the extension.
    """
    with psycopg.connect(dsn(settings)) as conn:
        if register:
            register_vector(conn)
        yield conn


def apply_schema(conn) -> list[str]:
    """Apply every file in sql/ in name order, in one transaction.

    The only place the database structure is set up. Every file must be safe
    to run twice, so this both builds an empty database and brings an
    existing one up to date. One commit at the end: Postgres DDL is
    transactional, so a failure part-way leaves nothing half-applied.

    Names must be `NNN_*.sql`. Name order is numeric order only because of the
    zero padding; a file named otherwise would be applied out of sequence with
    no warning, so it is refused instead.
    """
    files = sorted(SQL_DIR.glob("*.sql"))
    if not files:
        raise FileNotFoundError(f"no .sql files in {SQL_DIR}")
    misnamed = [f.name for f in files if not re.fullmatch(r"\d{3}_\w+\.sql", f.name)]
    if misnamed:
        raise ValueError(f"sql/ files not named NNN_*.sql: {misnamed}")

    for f in files:
        conn.execute(f.read_text(encoding="utf-8"))
    conn.commit()
    return [f.name for f in files]


def held_out_codes() -> set[str]:
    """Read the hold-out list from the generator's manifest.

    Read, never recompute. Recomputing the split here would let the index and
    the evaluation set drift apart if either seed or split logic ever changed,
    and the symptom would be silently inflated recall.
    """
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return set(manifest["held_out_codes"])


def load_catalogue_all() -> pd.DataFrame:
    """Every row in the parquet, unfiltered, with only the stored columns.

    Deliberately NOT generate.load_catalogue(), which drops rows with no
    product_name because they cannot serve as quote sources. That filter is
    correct for its purpose and wrong for this one (decision 013).
    """
    return pd.read_parquet(CATALOGUE_PARQUET)[CATALOGUE_COLUMNS]


def load_live_catalogue(conn) -> int:
    """Upsert every live catalogue row. Returns the number of rows loaded.

    Upsert rather than truncate-and-reload: `embedding` references `catalogue`
    with ON DELETE CASCADE, so truncating would destroy the embeddings, which
    are the only artifact here that costs money to rebuild.

    The hold-out exclusion is the only row filter applied. Rows with a blank
    product_name are loaded and will arrive as NULL; `rows_to_embed` is what
    keeps them out of the index.
    """
    df = load_catalogue_all()
    held = held_out_codes()
    live = df[~df["code"].isin(held)].copy()

    # pandas 3 uses NaN (a float) as the missing sentinel for its default str
    # dtype, and float("nan") is TRUTHY -- so `value or None` does not convert
    # it, and psycopg writes the literal text "NaN" into a TEXT column.
    # Coerce explicitly instead.
    #
    # product_name is in this loop as of decision 013. It was previously
    # guaranteed non-null by generate.load_catalogue()'s filter; that guarantee
    # is exactly what loading the unfiltered frame removes.
    for col in ("product_name", "brands", "categories"):
        cleaned = live[col].astype("string").str.strip()
        cleaned = cleaned.mask(cleaned == "")
        live[col] = cleaned.astype(object).where(cleaned.notna(), None)

    rows = [(r.code, r.product_name, r.brands, r.categories) for r in live.itertuples()]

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

    verify_holdout(conn)
    return len(rows)


def verify_holdout(conn) -> None:
    """Assert the catalogue's data contracts. Cheap, and all of them fail loudly.

    The name is narrower than what this checks -- renaming it would touch every
    call site and the handoff documents for no behavioural gain.

    Hold-out leak: if a held-out row ever reaches the index, every `absent`
    line in the evaluation set becomes findable, precision becomes
    unmeasurable, and nothing in the output would indicate a problem -- the
    numbers would simply be better than the truth.

    Sentinel leak: a missing value that arrived as the literal text "NaN" or
    "None" rather than NULL. pandas 3 uses NaN -- a float -- as the missing
    sentinel for its default str dtype, and float("nan") is truthy, so the
    obvious `value or None` does not convert it. Embedded, such a sentinel is
    a real token that quietly clusters every row missing that field. NULL does
    not match an IN list in SQL, so the 77 legitimately-null product_names do
    not trip this check.

    Row count: every non-held-out source row belongs here, blank designations
    included (decision 013). Checked against SOURCE_ROWS rather than against a
    count the caller supplies: the previous `expected=len(rows)` form could not
    detect a wrong filter, because the filter produced the expectation.

    Embeddability: the predicate that decides which rows reach `embedding` is
    pinned to an audited count, so a future loosening -- btrim missing a tab or
    a non-breaking space, say -- fails here rather than silently placing
    description-less rows in the index. Pinned to the constant rather than
    compared against the embedding count, which would be circular again: a
    loosened predicate would loosen both sides together and pass.
    """
    held = held_out_codes()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM catalogue WHERE code = ANY(%s)", (list(held),)
        )
        leaked = cur.fetchone()[0]

        cur.execute("SELECT count(*) FROM catalogue")
        total = cur.fetchone()[0]

        cur.execute(
            """
            SELECT count(*) FROM catalogue
            WHERE product_name IN ('NaN', 'nan', 'None', '<NA>')
               OR brands       IN ('NaN', 'nan', 'None', '<NA>')
               OR categories   IN ('NaN', 'nan', 'None', '<NA>')
            """
        )
        sentinels = cur.fetchone()[0]

        cur.execute(
            """
            SELECT count(*) FROM catalogue
            WHERE product_name IS NOT NULL
              AND btrim(product_name) <> ''
            """
        )
        embeddable = cur.fetchone()[0]

    if leaked:
        raise AssertionError(f"{leaked} held-out codes present in catalogue")
    if sentinels:
        raise AssertionError(
            f"{sentinels} rows hold a missing-value sentinel as literal text"
        )
    if total != SOURCE_ROWS - len(held):
        raise AssertionError(
            f"catalogue holds {total} rows, expected {SOURCE_ROWS - len(held)} "
            f"({SOURCE_ROWS} source - {len(held)} held out)"
        )
    if embeddable != EMBEDDABLE_ROWS:
        raise AssertionError(
            f"{embeddable} rows match the embeddability predicate, expected "
            f"{EMBEDDABLE_ROWS}; either the predicate or the data changed"
        )


def verify_embeddings(conn) -> None:
    """Assert that every embeddable row is embedded in every variant, once.

    Separate from `verify_holdout` because it is only true between runs, not
    during one: a resumed embedding pass is legitimately incomplete until it
    finishes. Call it at the end of the embedding script, not after a load.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM embedding")
        rows = cur.fetchone()[0]

    if rows != EMBEDDABLE_ROWS * VARIANTS:
        raise AssertionError(
            f"embedding holds {rows} rows, expected "
            f"{EMBEDDABLE_ROWS * VARIANTS} ({EMBEDDABLE_ROWS} x {VARIANTS} variants)"
        )


def main() -> None:
    """Set up the schema, load the catalogue and assert its contracts.

    Exists so that `python -m supplier_quote_matcher.db` does something
    visible. A module with no entry point exits silently when invoked with
    -m, which looks exactly like success. The database name is printed first
    so the target of every run is on screen before anything is written.

    Connects without registering pgvector (see connect()). Nothing here needs
    it afterwards either: the load writes only TEXT columns and verify_holdout
    only counts rows, so no vector value crosses this connection.
    """
    with connect(register=False) as conn:
        print(f"database: {conn.info.dbname}")
        applied = apply_schema(conn)
        print(f"applied schema: {', '.join(applied)}")
        n = load_live_catalogue(conn)
        print(f"loaded {n} catalogue rows")


if __name__ == "__main__":
    main()
