# supplier-quote-matcher

Matches the lines of supplier quotes (PDF *devis*) to a product catalogue. Each line is
resolved, flagged, or reported as absent. A confidence gate auto-approves the confident
matches and sends the rest to a human. No reply reaches a supplier without human approval.

Target pipeline: PDF → text (pypdf) → structured lines (LLM + pydantic `Rendered`) → exact
reference lookup, then cosine search in pgvector → margin gate → human approval in n8n →
results.

Built so far: generation, loading, embedding, retrieval, evaluation, PDF rendering,
extraction, matching with the confidence gate, the HTTP API (`api.py`) and its Docker
image, run in compose next to Postgres and n8n (decision 019), and the n8n workflows
(decision 020): Quote intake, Quote review, Error alerts.

## Commands

- Stack: `docker compose up -d --build` starts db, api and n8n; pause with
  `docker compose stop`. `docker compose up -d db` starts the database alone, for host
  runs. Never run `docker compose down -v` (it deletes `pgdata` and `n8n_data`).
- Run a module: `uv run python -m supplier_quote_matcher.<module>`
- Match and gate: `uv run python -m supplier_quote_matcher.match` matches every extracted
  line, gates it at the stored operating point, and writes `data/generated/gate/`
  (`decisions.jsonl`, `results.json`, `results.md`). Query embeddings come from the
  cache. If any query text still needs embedding, it prints the cost estimate and exits
  with code 2 without calling the API; `--pay` embeds them. A rerun costs $0 and is
  byte-identical.
- API: `API_KEY=… uv run python -m supplier_quote_matcher.api` (or
  `uv run uvicorn supplier_quote_matcher.api:create_app --factory --host 127.0.0.1 --port 8000`).
  Binds 127.0.0.1:8000 by default (`--host`, `--port`). `POST /quotes` (multipart field
  `file`, one single-page PDF, header `X-API-Key`) returns one gate decision per line.
  Open routes, no key: `GET /health` (echoes the stored threshold), `/docs` and
  `/openapi.json` (the key goes in through Authorize). PDFs are accepted as
  `application/pdf` or `application/octet-stream`; the `%PDF-` header decides.
- Tests: `uv run pytest`
- Lint and format: `uv run ruff check --fix src tests`, then `uv run ruff format src tests`
- Dependencies: `uv add` / `uv remove` only after approval. Commit `pyproject.toml` and
  `uv.lock` together.

## Things you can't guess from the code

- Compose services, all published on the host's 127.0.0.1 only: `db` (5432), `api`
  (8000), `n8n` (5678). Inside the compose network, services use service names: n8n
  calls the API at `http://api:8000`, the API reaches `db:5432`. The n8n-workflows
  stack also uses 5678, so only one of the two can run at a time.
- In its container the API binds 0.0.0.0 (the image's `CMD` passes `--host 0.0.0.0`),
  so other containers can reach it; host runs keep the 127.0.0.1 default. The bind
  address is an argument, not a setting, so no `.env` line can widen a host run.
- `api` gets the whole `.env` via `env_file`; compose's `environment` overrides
  `POSTGRES_HOST=db` and `POSTGRES_PORT=5432` (the `.env` values are for host runs). n8n
  gets no `env_file`, only `N8N_ENCRYPTION_KEY` (required) and `N8N_TIMEZONE`
  (default Europe/Paris).
- The API container mounts only `data/generated/manifest.json` (read-only) and
  `data/generated/extractions/cache/` (read-write), with `create_host_path: false`: a
  missing path stops `docker compose up`. On a fresh clone, run `generate` first (the
  extraction cache is committed). Everything else it reads (`src/`, `eval/`) is in the image.
- The image runs as uid/gid 1000 (build args `UID`, `GID`), the host user, so cache files
  it writes stay yours. Another host uid needs `docker compose build --build-arg UID=…`.
- The project is installed editable at `/app` in the image. Keep it that way: `match`,
  `db` and `generate` find `eval/` and `data/` via `Path(__file__).parents[2]`.
- Every file `pyproject.toml` names (`readme`, `license-files`) must be copied in the
  Dockerfile: a build on the host can't catch it (e4f0f66 broke the image build; found
  by the README test on 2026-12-21). `tests/test_dockerfile.py` checks it.
- `db.connect` has a 5 s connect timeout (`db.CONNECT_TIMEOUT_S`), so `/health` and the
  container health check fail fast instead of hanging.
- The n8n workflows live in `n8n/workflows/` (one JSON file per workflow);
  `n8n/README.md` covers import, credentials, the Google Sheet and publish order. The
  files are exports from the n8n editor: change the workflow in n8n and export it over
  the file, never hand-edit the JSON. An export may hold credential references (id and
  name) but no credential values and no pinned data (`pinData` absent or `{}`); check
  both before committing one.

- Under `data/`, only these are committed (decision 022): `data/raw/catalogue.parquet`
  (the frozen Open Food Facts extract; it cannot be re-selected identically),
  `data/generated/extractions/cache/` (recorded LLM answers: `extract` runs at $0),
  `data/generated/gate/` (the outputs behind the gate figures), and a README in
  `data/raw/` and `data/generated/`. The rest is git-ignored and rebuilds byte-identical
  at $0 (generate → render → extract), except `data/generated/pdfs/Screenshots/`, which
  was added by hand, is local only and is not rebuilt. The data is ODbL, not MIT.
  `data/generated/manifest.json` holds `held_out_codes`.
- `docs/decisions.md` is the decision log. Decisions 001–022 exist; 008 is a reserved stub;
  009 (PDF toolchain) is decided: ReportLab. The next new number is 023.
- API settings live in `config.ApiSettings` (a subclass, so batch scripts need no API key):
  `API_KEY` (required, SecretStr; startup fails without it), `API_ALLOW_PAID` (default
  false), `MAX_UPLOAD_MB` (default 5). The API reads `eval/operating_point.json` once at
  startup and refuses to start if it is missing, invalid, or names another variant,
  guard_k or embedding model.
- `eval/split.json` (190 tuning + 510 test line keys) and `eval/operating_point.json`
  (target, threshold, tuning figures) are tracked. Read them; never overwrite them. The
  split was built once from the archived 190-line set, which a fresh clone doesn't have.
  `match` checks on every run that the split still fits the data and that the operating
  point reproduces exactly, and stops if not.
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
- The extractor must output the same `Rendered` model defined in
  `generate.py`, so round-trip tests stay possible.
- Missing values: `float('nan')` is truthy, and pandas 3 uses NaN for missing strings. Check
  text previews with `repr()` before any paid run.
- Every file in `sql/` must be safe to run twice.
- The gate's threshold is stored unrounded and compared with `>=`, with no tolerance.
  Tests check both sides of it. Rounding is for display only; nothing rounded is read
  back to make a decision.
- Exact similarity ties (twins have identical vectors) are broken by `code`, in the SQL
  before `LIMIT` (`retrieve.search_vector`). Don't re-sort candidates afterwards.
- API paid guard: an uncached extraction or uncached query texts return 402 with the cost
  estimate unless `API_ALLOW_PAID` is true, and no OpenAI client is built. Never weaken
  this check or flip the default.
- API auth: `X-API-Key` compared with `hmac.compare_digest`, checked in middleware before
  the body is read. Never log or print the key (a test checks captured logs). Only
  `/health`, `/docs` and `/openapi.json` are open; every other route needs the key.
- `api.py` must not use `from __future__ import annotations`: FastAPI resolves string
  hints against module globals, so `Security(...)` on a key header created inside
  `create_app()` is lost and the key becomes a required query parameter.
- The API, `match`, `embed` and `evaluate` build their OpenAI client with
  `extract.openai_client()` (60 s timeout, 2 retries), for extraction and embedding alike.
  `smoke` goes through LangChain and passes the same `extract.REQUEST_TIMEOUT` and
  `MAX_RETRIES`; without them LangChain sets no timeout at all.
- Entry points (`api`, `db`, `db_smoke`, `embed`, `evaluate`, `extract`, `generate`, `match`,
  `render`, `smoke`, `threshold`) print what they did; a run that prints nothing counts as a failure. Library modules such
  as `retrieve`, `lc_retriever` and `config` have no `__main__`, so `python -m` on them
  does nothing by design.
- When other services run in Docker Compose, they reach the database by its service name
  `db`, not `localhost`. Set `POSTGRES_HOST` in `compose.yaml`; keep the `localhost`
  default in `config.py` for scripts run from the host.

## Secrets and cost

- Never read, print or commit `.env`. Before showing command output, check it for `sk-`.
- The OpenAI project is capped at $8. Before any batch embedding or LLM run, state the
  expected number of requests, tokens and cost, and wait for approval.
- Never commit anything under `.venv/` or `notes/`, nor anything under `data/` beyond the
  paths listed above. Add data files by explicit path; never `git add data/`.

## Scope

In progress: README and case study (FastAPI + Docker and the n8n workflows are done).

Deliberately out of scope: LangGraph (dropped milestone 5; langchain still
installs it as a dependency; don't import it), brand aliasing (decision 008), cross-language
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
