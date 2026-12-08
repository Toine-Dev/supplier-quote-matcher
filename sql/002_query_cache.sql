-- Cache for query (quote-line) embeddings.
--
-- The argument is reproducibility, not cost: 190 queries cost about $0.00005,
-- but an embedding API is a remote service whose outputs are not contractually
-- stable over time. Caching means re-running the evaluation measures changes
-- in the code rather than drift in the vendor's model.
--
-- Keyed on the text itself rather than a hash: désignations are short, and a
-- table you can read with a SELECT is worth more than a few saved bytes.

CREATE TABLE IF NOT EXISTS query_embedding (
    text  TEXT NOT NULL,
    model TEXT NOT NULL,
    vec   vector(1536) NOT NULL,
    PRIMARY KEY (text, model)
);
