# supplier-quote-matcher

Matches the lines of supplier quotes (PDF *devis*) to a product catalogue. Each line is
resolved, flagged, or reported as absent. A confidence gate auto-approves the confident
matches and sends the rest to a human. No reply reaches a supplier without human approval.

Target pipeline: PDF → text (pypdf) → structured lines (LLM + pydantic `Rendered`) → exact
reference lookup, then cosine search in pgvector → margin gate → human approval in n8n →
results.

Built so far: generation, loading, embedding, retrieval, evaluation, PDF rendering and
extraction. The API and n8n are not built yet.

## Commands

- Database: `docker compose up -d`; pause with `docker compose stop`. Never run
  `docker compose down -v` (it deletes the data volume).
- Run a module: `uv run python -m supplier_quote_matcher.<module>`
- Tests: `uv run pytest`
- Lint and format: `uv run ruff check --fix src tests`, then `uv run ruff format src tests`
- Dependencies: `uv add` / `uv remove` only after approval. Commit `pyproject.toml` and
  `uv.lock` together.

## Things you can't guess from the code

- `data/raw/` and `data/generated/` are git-ignored. `data/generated/manifest.json` holds
  `held_out_codes`.
- `docs/decisions.md` is the decision log. Decisions 001–015 exist; 008 is a reserved stub;
  009 (PDF toolchain) is decided: ReportLab. The next new number is 016.
- `sql/` holds numbered schema files, all safe to run twice. `db.apply_schema()` applies
  every file in name order, in one transaction; `python -m supplier_quote_matcher.db`
  calls it before loading.

## Invariants

Each of these comes from a real bug that produced a plausible wrong number, not an error.

- Read `held_out_codes` from the manifest; never recompute it. Held-out rows never enter
  `catalogue` or `embedding`.
- `db.load_live_catalogue()` upserts. Never truncate `catalogue`: embeddings reference `code`.
- Run `verify_holdout(conn)` after any load and `verify_embeddings(conn)` before any
  evaluation. Never add a condition that lets either be skipped.
- An assertion's expected value comes from a source the checked code can't influence (the
  manifest, an audited constant, the source file), never from that code's own output.
- Extracted text is compared against `printable(record)`, never the raw record (decision
  009 amendment).
- `db.py` must not import `generate.py`.
- `code` is TEXT everywhere (leading zeros matter). Money is `Decimal` end to end; a float
  anywhere in that chain is a bug.
- Randomness: one `random.Random` per line, seeded from a stable key. Never seed from `hash()`.
- Variant B (name + brand) is the production text representation. Changing `variant_text()`
  for B invalidates the evidence for decisions 010, 011 and 012.
- The extractor (not built yet) must output the same `Rendered` model defined in
  `generate.py`, so round-trip tests stay possible.
- Missing values: `float('nan')` is truthy, and pandas 3 uses NaN for missing strings. Check
  text previews with `repr()` before any paid run.
- Every file in `sql/` must be safe to run twice.
- Exact similarity ties (twins have identical vectors) are broken by `code`, in the SQL
  before `LIMIT` (`retrieve.search_vector`). Don't re-sort candidates afterwards.
- Entry points (`db`, `db_smoke`, `embed`, `evaluate`, `extract`, `generate`, `render`,
  `smoke`, `threshold`) print what they did; a run that prints nothing counts as a failure. Library modules such
  as `retrieve`, `lc_retriever` and `config` have no `__main__`, so `python -m` on them
  does nothing by design.
- When other services run in Docker Compose, they reach the database by its service name
  `db`, not `localhost`. Set `POSTGRES_HOST` in `compose.yaml`; keep the `localhost`
  default in `config.py` for scripts run from the host.

## Secrets and cost

- Never read, print or commit `.env`. Before showing command output, check it for `sk-`.
- The OpenAI project is capped at $8. Before any batch embedding or LLM run, state the
  expected number of requests, tokens and cost, and wait for approval.
- Never commit anything under `data/`, `.venv/` or `notes/`.

## Scope

In progress, in order: matching + gate → FastAPI + Docker → n8n workflow → README and
case study.

Deliberately out of scope: LangGraph (declared in pyproject.toml for the dropped
milestone 5; don't import it), brand aliasing (decision 008), cross-language
retrieval, an ANN index, OCR for scanned PDFs. Don't build these. If one starts to look
necessary, say so and suggest adding it to `notes/parking-lot.md`.

No dependency, Python or n8n upgrades until the scope above is finished.

## Working rules

- Non-trivial work starts in plan mode. No edits until the plan is approved.
- When a command fails, show the error and stop before changing anything.
- Decision log entries are short: the decision, the alternatives, one line of reasoning.
- Don't commit or push unless asked. One concern per commit.
- Before calling a piece done, run `git status -u` and list anything untracked or
  uncommitted.
