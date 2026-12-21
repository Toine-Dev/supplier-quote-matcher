# supplier-quote-matcher

Reads supplier quote PDFs, matches each line to a product catalogue, and sends the
matches it isn't sure of to a person.

A supplier quote (*devis*) lists products, quantities and prices. Someone has to check
each line against the products the business actually stocks. This project does that
check. Each line the model can read ends one of two ways:

- **Approved automatically**, when the match is clear.
- **Sent to a person**, who confirms the suggested product, picks one of the other two
  candidates, or chooses "None of these".

Lines whose numbers can't be read are counted on the quote but not reviewed.

A whole quote is refused, with the reason emailed to the business's own inbox (not to
the sender), when the file has more than
one page, has no text layer (a scan), is not a PDF, is encrypted or unreadable, or is
too large (over 5 MB by default).

## Results

On 510 synthetic test lines, it approved 123 automatically, with one wrong match, and
sent the rest to a person.

| What was measured | Result | Scope |
|---|---|---|
| Extraction: every field of a line read correctly | 700 of 700 lines, 100.0% [99.5–100.0] | All 700 lines (157 quotes), not just the test split. Not a held-out measurement (see [Extraction](#extraction)). |
| Lines approved automatically, description path | 53 of 440 (12.0%) | Test split; lines matched by their description |
| Lines approved automatically, barcode path | 70 of 70 | Test split; lines that quote a barcode |
| Accuracy of automatic approvals, description path | 52 of 53 correct. Target 99%; measured 98.1% [90.1–99.7] | Test split |
| Accuracy of automatic approvals, barcode path | 70 of 70 correct: a mechanical check, since synthetic barcodes cannot be wrong | Test split; the real evidence is the [swap test](#barcode-path) |
| Products not in the catalogue, kept from automatic approval | 79 of 80 | Test split, answer class `absent` |
| Lines with several equally good answers, kept from automatic approval | 100 of 100 | Test split, answer class `ambiguous` |

Test quotes are synthetic, from a single template; real supplier documents vary more in layout and number format.

Brackets are Wilson 95% intervals. Lines were read by `gpt-4.1-mini-2025-04-14` from
pypdf layout-mode text. The gate rows use the 510 test lines, which played no part in
setting the threshold (0.2826, for a 99% target), with `text-embedding-3-small`
embeddings of product name + brand.

The gate figures come from the author's run. You can check them against the committed
files in [`data/generated/gate/`](data/generated/gate/), but a fresh clone cannot
recompute them, because they depend on the author's catalogue embeddings (decision 022).

## How it works

```mermaid
flowchart LR
    A["Email with a quote PDF"] --> B["n8n: Quote intake"]
    B --> C
    subgraph API ["API: POST /quotes"]
        C["pypdf: page text, layout mode"] --> D["gpt-4.1-mini: header and lines"]
        D --> E["Barcode lookup and description search"]
        E --> F{"Confidence gate"}
    end
    F -- "clear match" --> G["Google Sheet: approved automatically"]
    F -- "not sure" --> H["Review email"]
    H --> I["n8n: Quote review form"]
    I --> J["Google Sheet: approved, corrected or no match"]
    B -- "quote refused" --> K["Email with the reason"]
```

n8n watches a mailbox, sends each quote PDF to the API, and writes the results to a
Google Sheet. The API reads the page, asks a language model for the quote's lines, and
looks each line up in the catalogue. The gate only approves a line when the best
candidate is clearly ahead of the second best. Everything else waits for a person.

## The confidence gate

Each line is matched to its nearest catalogue products by meaning (cosine similarity
of embeddings, Postgres + pgvector). The gate looks at the **gap between the best and
the second-best candidate** (the margin), not at how similar the best one is. In a food
catalogue, a product that isn't stocked still has a close neighbour, so high similarity
doesn't mean the right product was found. A small gap flags missing products, near
twins and wrong matches alike (decision 011).

### Description path

A line without a barcode is approved when its margin is at least 0.2826. That threshold
was set on the 190 tuning lines only (decision 016). The 99% target was chosen before
anything was measured, because a wrong automatic approval costs more than a person's
check.

**Target 99%; measured 98.1% [90.1–99.7]** on the test split: 52 of 53 automatic
approvals correct. This test set cannot confirm 99%: even with no errors, the Wilson
lower bound reaches 99% only after about 380 automatic approvals (decision 016), and
the description path made 53.

The one wrong approval: quote Q-2026-0151, line 3, "Bull's Eye Original", a product
held out of the catalogue. It was approved as "Bull's Eye BBQ Sauce", with a margin
0.0008 above the threshold. The threshold was not moved: adjusting it after seeing a
test error would make the test figures look better than they are.

### Stricter target, fewer errors, more work for a person

Test split, from [`results.md`](data/generated/gate/results.md):

| Target | Threshold | Description path: approved | wrong | All lines: approved | wrong |
|---|---|---|---|---|---|
| 95% | 0.1100 | 211 of 440 | 18 | 281 of 510 | 18 |
| 99% | 0.2826 | 53 of 440 | 1 | 123 of 510 | 1 |

Moving from 95% to 99% sends 158 more test lines to a person and prevents 17 wrong
approvals. At 95%, the description path measured 91.5% [86.9–94.5], below its own
target. A 98% target selects the same threshold as 99%. Which trade-off is acceptable is
the client's decision.

On all lines at 99%, accuracy reads 99.2% [95.5–99.9] (122 of 123). That figure
includes the 70 barcode lines, which cannot be wrong in synthetic data, so the
description-path figure above is the one to read.

### Trap lines, by answer class

Test lines whose right answer is "not in the catalogue" (`absent`) or "several products
fit equally" (`ambiguous`). The set was built to test these lines, so their share is
not a production estimate.

| Answer class | Test lines | Approved automatically at 95% | at 99% |
|---|---|---|---|
| `absent` | 80 | 13 | 1 |
| `ambiguous` | 100 | 5 | 0 |

Every one of the 18 wrong approvals at 95% was a trap line (decision 016).

### Barcode path

A barcode found in the catalogue is approved only if that product is also among the
top 5 candidates for the line's description (decision 017). On the test split, 70 of
70 barcode lines were approved, all correct. Generated barcodes are always right, so
this only shows that the path works.

The evidence is the **swap test**: in memory, at no cost, each test barcode line was
given every other line's barcode, skipping exact twins. The guard caught 6,921 of 6,930 wrong barcodes. For
61 of 70 lines [77.3–93.1], every swap was caught, and 0 of 70 correct barcodes were
blocked [0.0–5.2]. Random swaps are easier to catch than real mistakes, such as the
right product in the wrong size, so this flatters the guard.

## Extraction

The model reads the page text as pypdf extracts it in **layout mode**, which keeps the
gaps between columns (decision 015). Each quote was drawn twice, row by row and column
by column: the pages look identical, but their hidden text order differs
(decision 009). In layout mode, the two drawings of every quote gave identical text
(157 of 157), so layout mode doesn't depend on the hidden text order, and each quote
is extracted once.

| Text given to the model | All fields of a line correct | Descriptions moved to another line (lines / quotes) |
|---|---|---|
| Layout mode (used) | 100.0% [99.5–100.0] | 0 / 0 |
| Plain, drawn row by row | 97.4% [96.0–98.4] | 0 / 0 |
| Plain, drawn column by column | 70.1% [66.6–73.4] | 42 / 23 |

Scope: all 700 lines in 157 quotes, model snapshot `gpt-4.1-mini-2025-04-14`,
temperature 0, 471 calls, $0.33. The prompt (version 1) was written for this one
template, and there is no separate held-out set, so 100% is not a held-out measurement.
Lines on one quote are not independent, so the intervals are slightly optimistic.
`extract` rebuilds these figures at $0 from the committed cache, in
`data/generated/extractions/results.md`.

## Key decisions

Each is one entry in [`docs/decisions.md`](docs/decisions.md).

- **Gate on the margin, not on similarity** (011): absence looks like a slightly worse
  match, not like no match.
- **Catalogue text = product name + brand** (010), chosen by measurement over name
  alone and name + brand + category.
- **99% target, fixed before measuring; threshold set on tuning lines only** (016).
- **A barcode must agree with the description (top 5)** (017).
- **Layout-mode text from pypdf, no OCR** (004, 015).
- **Postgres + pgvector, exact search, no approximate index** (006): a few thousand
  products don't need one.
- **Paid API calls off by default** (018).
- **Review is a separate n8n form; pending lines wait in the sheet** (020), so nothing
  waits inside n8n and reviews survive restarts.

## The API

`POST /quotes` takes one single-page PDF (multipart field `file`, header `X-API-Key`)
and returns one gate decision per line, with the top 3 candidates (decision 018). It
answers synchronously. `GET /health`, `/docs` and `/openapi.json` need no key. Docker
Compose runs it next to Postgres and n8n, all on the host's 127.0.0.1 only
(decision 019).

It makes the same decisions as the batch run: checked on all 314 generated PDFs
(1,400 lines), with 0 differences, both on the host and in the container.

Responses that refuse the quote's content: 415 (not a PDF), 413 (too large), 422 (more
than one page, no text layer, encrypted, unreadable, or extraction failed). Set-up
errors, not about the quote: 401 (wrong or missing API key) and 402 (the quote needs a
paid OpenAI call and paid calls are off; the response gives the cost estimate).

## The n8n workflows

Three workflows, exported to [`n8n/workflows/`](n8n/workflows/); set-up in
[`n8n/README.md`](n8n/README.md) (decisions 020–021).

- **Quote intake** polls Gmail, skips emails it has already seen, sends the first PDF
  to the API, writes one row per quote and per line to a Google Sheet, and emails a
  review link for any quote with lines for a person.
- **Quote review** is the form that link opens: one drop-down per waiting line. A line
  ends as `approved by a person` (candidate 1), `corrected` (candidate 2 or 3) or
  `no match`. "Corrected" means the search's first choice was wrong, and the gate did
  its job by sending the line to a person.
- **Error alerts** emails the failed step when either workflow fails.

Known limits:

- Each email is processed at most once. If a run fails partway, the email is not
  retried: an alert goes out, and a person finishes that quote by hand.
- Only the first PDF in an email is processed; others are ignored without notice.
- The review link points to `localhost:5678`, so it works only on the machine running
  n8n. The form has no sign-in, so decisions are recorded as `review form`, not by
  name. If two people submit the same review, the last one wins.
- The inbox is shared with a triage demo: a quote with the `+triage` address in Cc goes
  to triage instead (decision 021). Test quotes must come from an address other than
  the demo account.
- Google sign-ins expire after 7 days while the OAuth app is in Testing mode.
- Lines whose numbers can't be read are only counted on the quote; they get no row and
  no review.
- Supplier text inserted into the HTML emails is not escaped.

## Running it

What a fresh clone can do:

| Step | Needs | OpenAI cost |
|---|---|---|
| Tests, and rebuild the test quotes, PDFs and extractions | uv | $0 |
| Start the stack, load and embed the catalogue | Docker, an OpenAI key | about $0.003, once |
| Send a test PDF to the API | the above, `API_ALLOW_PAID=true` | a fraction of a cent per quote |
| Run the n8n workflows | the above, your own Google account | as above |
| Recompute the gate figures | the author's database | not possible; see step 6 |

On 2026-12-21, a fresh clone at commit `35a7c5e` ran steps 1–5 as written, and step 7's
n8n page opened: 138 tests passed, the rebuild was byte-identical to the author's files,
embedding the catalogue cost $0.0023, and the API made the same decisions as the
committed run for Q-2026-0001 (5 of 5).

**Before you start**, install [uv](https://docs.astral.sh/uv/), Docker with the Compose
plugin, and `openssl`. Then clone the repository and run every command below from its
folder. Create `.env` and fill in **every** value:

```bash
git clone https://github.com/Toine-Dev/supplier-quote-matcher.git
cd supplier-quote-matcher
cp .env.example .env && chmod 600 .env
openssl rand -hex 32   # N8N_ENCRYPTION_KEY: generate it first, and keep it
openssl rand -hex 24   # POSTGRES_PASSWORD
openssl rand -hex 32   # API_KEY
# OPENAI_API_KEY: your own key from platform.openai.com
```

Changing `N8N_ENCRYPTION_KEY` later makes the credentials stored in n8n unreadable.

**1. Tests and the $0 rebuild** (no OpenAI calls):

```bash
uv sync
uv run pytest
uv run python -m supplier_quote_matcher.generate   # test quotes and manifest
uv run python -m supplier_quote_matcher.render     # PDFs
uv run python -m supplier_quote_matcher.extract    # extractions, from the committed cache
```

Run these before step 2: the API container mounts the manifest and the extraction
cache, and Compose stops if they are missing.

**2. Start the stack** (Postgres, the API, n8n):

```bash
docker compose up -d --build
docker compose ps    # wait until db and api show (healthy)
```

Your host user should be uid 1000; otherwise build with
`docker compose build --build-arg UID=$(id -u) --build-arg GID=$(id -g)`. Port 5678 can
be used by only one n8n at a time.

**3. Load the catalogue** ($0):

```bash
uv run python -m supplier_quote_matcher.db
```

**4. Embed the catalogue. This calls OpenAI as soon as it starts**, with no `--pay`
step: about $0.003 for three text versions of 2,631 products (decision 010). That is
the 3,000-row catalogue minus 292 products held out to play "not in the catalogue"
and 77 with no product name, which can't be embedded (decision 013).

```bash
uv run python -m supplier_quote_matcher.embed
```

**5. Send a test PDF to the API.** Your database has no embeddings yet for the quote
lines, so with `API_ALLOW_PAID=false` every quote returns 402 with a cost estimate. Set
`API_ALLOW_PAID=true` in `.env`, then restart the API:

```bash
docker compose up -d api
curl -s http://127.0.0.1:8000/quotes \
  -H "X-API-Key: <your API_KEY>" \
  -F "file=@data/generated/pdfs/Q-2026-0001.rows.pdf;type=application/pdf"
```

The 314 generated PDFs are in the extraction cache, so only their lines' embeddings
are paid for. Any other PDF also pays for extraction. Your catalogue embeddings are new,
so a line close to the threshold may be decided differently from the committed
`decisions.jsonl`. Interactive docs: <http://127.0.0.1:8000/docs>.

**6. Don't run `match`.** It recomputes the threshold from your embeddings and stops
if the result differs from `eval/operating_point.json`; new embeddings are never
bit-identical, so it stops, after paying for the query embeddings if you passed
`--pay`. To check the gate figures, read `data/generated/gate/` instead.

**7. n8n** is at <http://localhost:5678>. Follow [`n8n/README.md`](n8n/README.md): it
needs your own Google account, an OAuth client, a Google Sheet with fixed headers and a
Gmail label and filter.

Pause everything with `docker compose stop`. `docker compose down -v` deletes the
database and n8n's stored credentials; use it only to start over.

## Limits and next steps

- **French number and date formats, VAT.** The test quotes print plain numbers
  (`1234.56`), ISO dates, and prices excluding VAT with no VAT lines. The extractor
  reads only plain numbers: `1 234,56 €` and `1234,56` are both rejected, so such
  lines would be counted as unreadable and not reviewed.
- **Several supplier templates.** Only one layout has been measured (decision 015).
- **Scanned PDFs.** No OCR: a PDF without a text layer is refused (decisions 004, 018).
- **Multi-page documents.** Refused rather than cut short (decision 018).
- **Several PDFs per email.** Only the first is processed (decision 020).

## Status

A portfolio project, complete as of December 2026. The scope is frozen.

## Licence and credits

- **Code:** MIT, see [`LICENSE`](LICENSE).
- **Data:** the catalogue and everything derived from it under `data/` is an extract of
  [Open Food Facts](https://world.openfoodfacts.org), shared under the
  [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/),
  with contents under the
  [Database Contents License (DbCL) 1.0](https://opendatacommons.org/licenses/dbcl/1-0/).
  It is not covered by the MIT licence. Contains information from Open Food Facts,
  made available under the ODbL. Source and selection: decision 007 and
  [`data/raw/README.md`](data/raw/README.md).
- **Font:** DejaVu Sans, used to draw the test PDFs, under its own licence:
  [`LICENSE-DejaVu.txt`](src/supplier_quote_matcher/fonts/LICENSE-DejaVu.txt).
