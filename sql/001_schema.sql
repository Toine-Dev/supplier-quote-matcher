-- Schema for the catalogue and its embeddings.
--
-- Only LIVE catalogue rows are ever loaded here. Held-out rows (the `absent`
-- class of the evaluation set) must never reach this database: a row that is
-- not present cannot be returned by a query, which makes the hold-out
-- structurally guaranteed rather than conditionally correct.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS catalogue (
    code         TEXT PRIMARY KEY,
    product_name TEXT NOT NULL,
    brands       TEXT,
    categories   TEXT
);

-- One row per (product, representation variant, model).
--
-- Deliberately a separate table rather than vector columns on `catalogue`:
-- adding a fourth representation or a second embedding model is then an
-- INSERT, not a schema migration. `source_text` records exactly what was
-- embedded, because debugging a bad match always begins with "what string
-- did we actually send?" -- and re-deriving it later assumes the derivation
-- has not changed.
CREATE TABLE IF NOT EXISTS embedding (
    code        TEXT NOT NULL REFERENCES catalogue(code) ON DELETE CASCADE,
    variant     TEXT NOT NULL,
    model       TEXT NOT NULL,
    source_text TEXT NOT NULL,
    vec         vector(1536) NOT NULL,
    PRIMARY KEY (code, variant, model)
);

-- No ANN index (HNSW / IVFFlat) at this scale, on purpose.
--
-- An approximate index trades recall for speed. With ~2,600 rows an exact
-- sequential scan is sub-millisecond, so there is no speed to gain -- and any
-- recall the index lost would be indistinguishable from recall lost by the
-- embedding representation under test, confounding the experiment.
-- Revisit at ~100k rows, and measure the index's own recall cost separately.
