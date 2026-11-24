"""Database smoke test: connects to Postgres, checks pgvector, runs a tiny nearest-neighbour query."""

import numpy as np
import psycopg
from pgvector.psycopg import register_vector

from supplier_quote_matcher.config import get_settings


def main() -> None:
    settings = get_settings()
    with psycopg.connect(
        host=settings.postgres_host,
        port=settings.postgres_port,
        dbname=settings.postgres_db,
        user=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        autocommit=True,
    ) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(conn)

        version = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()[0]
        print("pgvector version:", version)

        conn.execute(
            "CREATE TEMPORARY TABLE smoke_items (name text, embedding vector(3))"
        )
        items = [
            ("bolt", np.array([1.0, 0.0, 0.0])),
            ("nut", np.array([0.9, 0.2, 0.0])),
            ("glove", np.array([0.0, 0.0, 1.0])),
        ]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO smoke_items (name, embedding) VALUES (%s, %s)", items
            )

        query = np.array([1.0, 0.1, 0.0])
        rows = conn.execute(
            "SELECT name, embedding <=> %s AS distance FROM smoke_items ORDER BY distance",
            (query,),
        ).fetchall()
        for name, distance in rows:
            print(f"{name}: cosine distance {distance:.3f}")


if __name__ == "__main__":
    main()
