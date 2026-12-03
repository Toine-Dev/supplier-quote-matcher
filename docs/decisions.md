# Decision log

Short records of this project's significant technical decisions: what was
decided, why, and what it costs. Entries are never deleted; a changed
decision is marked *Superseded* and a new entry explains the change.

## 001 — Scope and name: supplier quotes, not invoices
- **Date:** 2026-11-22
- **Status:** Accepted
- **Context:** France's e-invoicing reform is moving invoices to structured
  electronic formats from September 2026, which reduces the need to extract
  them from PDFs. Supplier quotes and purchase orders remain unstructured
  documents that someone has to read and reconcile by hand.
- **Decision:** Target supplier quotes and order documents. Name the project
  after its core value, matching against a client's catalogue:
  `supplier-quote-matcher`.
- **Alternatives considered:** An invoice-focused pipeline (a shrinking
  problem in France); a generic "document extraction" project (extraction is
  a commodity that existing APIs already handle).
- **Consequences:** The evaluation focuses on matching accuracy rather than
  extraction alone.

## 002 — Python 3.13
- **Date:** 2026-11-22
- **Status:** Accepted
- **Context:** Python 3.15 was released in October 2026, and some compiled
  libraries lag behind new versions. Python 3.14 is widely supported but
  still shows occasional edge cases in the AI library stack.
- **Decision:** Python 3.13, pinned in `.python-version` and in
  `requires-python = ">=3.13"`.
- **Alternatives considered:** 3.14 (longer support, more compatibility
  risk); 3.15 (too new).
- **Consequences:** 3.13 receives security fixes only. Revisit in 2027:
  moving to 3.14 is a one-line change in two files, plus re-locking.

## 003 — OpenAI embeddings for catalogue matching
- **Date:** 2026-11-22
- **Status:** Accepted
- **Context:** Quote lines are matched against a catalogue of a few thousand
  products using semantic similarity, which requires text embeddings. Supplier
  documents are already sent to an LLM provider for extraction.
- **Decision:** Use OpenAI's embedding API, called through a single embedding
  function so the provider can be swapped.
- **Alternatives considered:** A local sentence-transformers model on CPU-only
  PyTorch. It keeps the catalogue on the machine and costs nothing per call,
  but adds about 1 GB of dependencies, and only protects the catalogue: the
  more sensitive supplier documents still go to the LLM for extraction.
- **Consequences:** A small per-call cost and a dependency on OpenAI's
  availability. For clients with strict data-residency requirements, the
  coherent path is switching provider for both extraction and embeddings (an
  EU-resident project or an EU-hosted provider), which the single function
  keeps cheap.

## 004 — Text extraction with pypdf
- **Date:** 2026-11-22
- **Status:** Accepted
- **Context:** The evaluation set uses synthetic, digitally generated PDFs,
  which contain a real text layer.
- **Decision:** Extract text with `pypdf`: local, free, deterministic.
- **Alternatives considered:** OCR APIs (Azure Document Intelligence, Mindee),
  needed for scanned documents but adding cost and run-to-run variability.
- **Consequences:** Extraction is identical on every run, so evaluation
  metrics measure matching rather than OCR noise. Layout and tables come out
  as plain text; structured LLM extraction (pydantic models) handles the
  clean-up. Scanned documents are out of scope until an OCR provider is
  added; its accuracy impact will then be measured separately.

## 005 — pandas for tabular data
- **Date:** 2026-11-22
- **Status:** Accepted
- **Context:** The catalogue (a few thousand rows, stored as Parquet) and the
  evaluation results need loading and analysis.
- **Decision:** pandas, with pyarrow for Parquet support.
- **Alternatives considered:** polars, which is faster but irrelevant at this
  data size, and less familiar to most client teams.
- **Consequences:** Familiar to most maintainers; can be revisited if data
  volumes grow by orders of magnitude.

## 006 — Postgres + pgvector for vector search
- **Date:** 2026-11-23
- **Status:** Accepted
- **Context:** Quote lines are matched against a catalogue of a few thousand
  products by semantic similarity, which means storing embeddings and
  searching them by distance. The project also needs ordinary relational
  data: catalogue rows, quote lines, match decisions and human approvals.
- **Decision:** PostgreSQL 18 with the pgvector extension, run locally with
  Docker Compose (`pgvector/pgvector:pg18`), with the data in a named volume.
- **Alternatives considered:** A dedicated vector database (Qdrant, or
  Pinecone as a managed cloud service): built for very large-scale vector
  search, but a second system to run alongside a relational database. An
  in-memory index (FAISS): fast, but nothing is persisted, and there are no
  relational data or transactions.
- **Consequences:** One database holds the vectors and the business data
  they relate to, so a match and its approval can be stored together and
  queried with plain SQL. Postgres is widely known, already run by many
  clients, and can be hosted anywhere, including in the EU. Exact
  nearest-neighbour search is fast enough at a few thousand rows; an
  approximate index (HNSW) can be added if the catalogue grows to hundreds
  of thousands of rows. Major Postgres upgrades need a deliberate migration,
  so the image is pinned to `pg18`.

## 007 — Catalogue data: source, licence, sampling, and location

**Date:** 2026-12-03

**Context.** The project needs a product master to match supplier quote lines
against. A 3,000-row slice exists from `invoices-v1`. The repo becomes public
at milestone 7.

**Provenance (verified in `invoices-v1/src/invoices/catalogue.py`).**
- Source: Open Food Facts Parquet export on Hugging Face
  (`openfoodfacts/product-database`, `food.parquet`).
- Filter: `list_contains(countries_tags, 'en:france')`.
- Selection: `LIMIT 3000`, no `ORDER BY` — a convenience sample, not random.
- Snapshot date: 2026-08-20.

**Decision.**
- The catalogue lives at `data/raw/catalogue.parquet`, git-ignored. The
  database is never committed. Reproducibility comes from a rebuild script
  with a pinned selection.
- Open Food Facts is attributed in the README (database under ODbL, contents
  under the Database Contents License).
- `code` is TEXT in Postgres, never a numeric type: 31% of codes are 8 chars
  and all are zero-padded.
- The slice is kept as-is despite a known sampling bias (see below).

**Known bias, accepted.** Because the selection was `LIMIT` without
`ORDER BY`, every code falls in the 000–004 prefix range — US/Canada-issued
GS1 prefixes. French-issued codes (30–37) are absent. The catalogue therefore
reads as an importer of Anglo/American and Asian grocery products sold in
France, not as a French domestic distributor. The client scenario is framed
accordingly.

**Measured baseline (3,000 rows).**
| Property | Value |
|---|---|
| Unusable `product_name` | 2.6% |
| Missing `brands` | 14.4% |
| Missing `categories` | 47.5% |
| Rows not uniquely identified by name | 8.8% (265 rows / 107 names) |
| Rows not separable by name + normalised brand | ≥3.3% (floor; true value higher) |

`brands` and `categories` are comma-separated multi-value fields with
inconsistent delimiters, so string equality understates true duplication.
Exact resolution requires brand aliasing — deferred to decision 008.

**Rejected.** (a) Committing the Parquet file — distributes a derived
database for no engineering benefit. (b) Rebuilding with a random or prefix-stratified sample — the only cost of the bias is thin French-language content for cross-language retrieval testing, and whether that matters is not knowable until retrieval is measured at milestone 2. Revisit then, with evidence.
