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

→ *Superseded in part* 2026-12-20 by decision 022: the catalogue is now committed.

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


## 008 — Brand aliasing
**Date:** reserved 2026-12-03 · **Status:** Deferred, not yet decided
**Question.** `M&S` / `Marks & Spencer` / `Marks And Spencer` / `M&S Food` are
the same brand under four strings, so brand equality understates duplication
(decision 007 measures a ≥3.3% floor on rows not separable by name + brand).
Intended shape: an offline LLM enrichment step producing a reviewable CSV, not
a runtime component — deterministic, auditable, client-signable. Benefit to be
measured against the 190-line evaluation set.
**Blocked on.** Nothing. Measurable now that the evaluation set exists. The ~40
description-less `Marks & Spencer` rows from decision 013 are a ready worked
example.

## 009 — PDF toolchain: ReportLab (canvas)
**Date:** 2026-12-10 · **Status:** Accepted

Each test quote is drawn from one visual template in two orders, row by row and
column by column, giving pixel-identical pages with different text layers.
Alternative: WeasyPrint, which is easier to style, but its text order follows
the HTML, so it can't vary the text layer independently of how the page looks,
and it needs Pango system libraries. Reason: `spikes/spike_009_text_order.py`
showed that plain pypdf extraction differs between the two orders while
layout-mode extraction is identical. Drawing order is a hidden property of real
PDFs, and ReportLab lets us control it. Points milestone 3 towards layout-mode
extraction.

→ Amended 2026-12-10: characters above U+FFFF (emoji; 2 of 700 lines) are
removed by `printable()`, shared by the renderer and all checks, because
ReportLab 5.1.3 writes them to the text layer in a form pypdf can't read, and
doesn't shape flags; and runs of whitespace (8 of 700 lines) are collapsed to
one space, because a printed page can't show the difference and layout-mode
extraction reads a wide gap as a column break. The answer key is unaffected: it refers to
catalogue codes, not text.


## 010 — Catalogue text representation: settle it by experiment, with predictions recorded first

**Date:** 2026-12-05 · outcome appended 2026-12-06

**Context.** Retrieval compares a query vector against one vector per catalogue row. The
embedding model takes a single string, so the four catalogue columns must be collapsed into
one. That choice sets the ceiling on every recall figure in the project: information absent
from the embedded string cannot influence retrieval, and information present in it that never
appears in queries adds noise.

Queries are supplier `désignation` strings — a product name, usually a brand, sometimes a pack
size; six to twelve words. Retrieval degrades when the document side and the query side
describe the same thing at different levels of detail.

Three candidate representations:

| Variant | Text | Known data constraint |
|---|---|---|
| A | `product_name` | Uniform across all rows |
| B | `product_name — brands` | 14.4% of rows have no brand, so those rows are variant A inside a variant-B corpus |
| C | `product_name — brands — categories` | 47.5% of rows have no category; taxonomy strings are long and unlike supplier wording |

Embedding the full catalogue costs roughly 53,000 tokens per variant; at $0.02 per million
tokens (`text-embedding-3-small`, 1536 dimensions) all three variants together cost about
$0.003. The question is therefore cheaper to measure than to argue about.

**Decision.**

1. Build all three representations and choose between them by measurement on the existing
   190-line evaluation set, rather than by reasoning. *(Amended at outcome: the planned
   headline metric was recall@5, which turned out to be saturated. recall@1 was used instead.)*
2. Where a field is empty, **omit it** rather than inserting a placeholder. Placeholder tokens
   ("marque inconnue") inject meaningless signal into 14.4% of the corpus.
3. **Do not normalise text before embedding in the first run.** Lowercasing and stripping
   accents would make the `name_case` and `name_deaccent` modes score at ceiling by
   construction, leaving no evidence of what those failure modes actually cost. Measure the
   unnormalised baseline, then add normalisation as a second run and report the delta.
4. Record predictions before measuring (below). Any embedding result admits a plausible
   post-hoc explanation, which makes post-hoc explanation nearly uninformative. Predictions
   recorded in advance turn the exercise from a demonstration into a test.

**Consequences.**
- Three representations to build and three evaluation runs, at negligible cost.
- Variant B is not a single representation but two, mixed roughly 86/14. A sub-analysis must
  compare branded against unbranded rows within B; if unbranded rows underperform materially,
  that is an argument for sourcing brand data — a client conversation, not an engineering fix.
- Normalisation becomes a measurable improvement with a stated size rather than an unexamined
  default.
- Separator and template wording (`name — brand` versus a labelled form) are a second-order
  knob, deliberately not varied in this experiment.

**Rejected.**
- *Choosing a representation by argument.* At a third of a cent, measurement is cheaper than
  the discussion.
- *Normalising from the start.* Produces the same final system with none of the evidence.
- *Testing text variants and normalisation together as a 3 × 2 factorial.* Still cheap, but it
  doubles the analysis and obscures the narrative. Sequential is clearer: measure the problem,
  then fix it, then report the recovery.

### Recorded before measuring — 2026-12-05

**Analysis plan.** The variants overlap: 38.2% of variant-C rows are byte-identical to variant
B (no category), and 8.5% are identical to A (neither field). An all-rows comparison therefore
dilutes the effect of each added field by the proportion of rows where that field is absent.
Report the all-rows figure alongside a comparison stratified to rows where the variants
actually differ. *(Amended at outcome: the all-rows figure was originally described here as
"production-realistic". That was wrong — the mode mix was chosen for statistical power, not to
match any real distribution of supplier quotes, so no figure from this set estimates production
performance.)*

**Embedded length.** Mean tokens per document: A 6.9, B 10.6, C 27.1. A supplier `désignation`
is roughly 8–12 tokens, so variant B matches the query length distribution and variant C is
~2.5× longer, the excess being taxonomy vocabulary absent from queries. Strengthens the prior
that C underperforms.

| # | Question | Prediction |
|---|---|---|
| 1 | Highest recall overall | B, by 3–6 points over A (confidence ~60%) |
| 2 | Does C beat A? | No — C loses to both A and B |
| 3 | `name_deaccent` versus `baseline_name` | Costs 2–5 points; subword tokenisers tolerate accent variation better than exact matching does |
| 4 | `brand_omitted` under B versus under A | Worse under B — the query has lost a field the document still carries |
| 5 | Unbranded rows within variant B | Underperform branded rows in the same corpus |

### Outcome — measured 2026-12-06

**Setup.** 190 generated lines (170 scorable, 20 `absent`), seed 20261204,
`text-embedding-3-small`, exhaustive cosine search over 2,631 live rows,
`use_reference=False` so the vector path is measured alone.

**Decision: variant B — product name plus brand.**

#### Headline

recall@5 is saturated on this corpus (0.86–1.00 across every mode and variant) and cannot
discriminate. **recall@1 is the metric that answers the question.** Paired sign test over the
170 scorable lines:

| Comparison | Discordant | Split | p | |
|---|---|---|---|---|
| B vs A | 20 | 18–2 | 0.0004 | significant |
| B vs C | 26 | 24–2 | 0.00001 | significant |
| A vs C | 30 | 18–12 | 0.36 | not significant |

The unpaired comparison showed almost nothing: 150 of 170 lines scored identically under B and
A, so the informative 20 were diluted in 150 uninformative ones and every Wilson interval
overlapped. **The variants are scored on the same lines, so the comparison is paired and must
be analysed that way.**

#### The effect is concentrated, and larger than the average suggests

Restricted to `unique` lines, split by whether the source row carried a brand — the only rows
where A and B differ at all:

| Source | n | A | B | Gain |
|---|---|---|---|---|
| Unbranded | 18 | 1.000 | 1.000 | 0 — documents are byte-identical |
| **Branded** | **120** | **0.858** | **0.975** | **+11.7 points** |

Paired on branded rows: B better on 14, A better on 0, tied on 106 (p = 1.2e-4). B's correct
answers are a strict superset of A's.

**Reportable statement:** on the 87% of lines where the two representations actually differ,
adding the brand lifts recall@1 from 0.86 to 0.98 — a 5× reduction in the error rate. The
all-rows figure of +1.0 point was diluted by rows where the two representations are the same
string.

#### Ambiguous lines

recall@1 is capped at 1/|truth set| for ambiguous lines; with 32 such lines (mostly pairs, one
with 7 codes) the attainable mean is **0.437**. Against that ceiling: A 87%, **B 96%**, C 76%.
Variant C's worst result anywhere is ambiguous recall@3 at 0.706 against B's 0.912 — these
groups share name *and* brand, so category is the only differentiator and it actively hurts.

#### Reranking headroom

recall@1 → recall@5 gap: A 0.18–0.21, B 0.06–0.07. Under A a reranker could recover a lot;
under B there is little left to recover. **Reranking is not a priority given variant B.**

#### Predictions, scored

| # | Prediction | Outcome |
|---|---|---|
| 1 | B wins by 3–6 points | **Correct in direction.** All-rows gap 1.0 pt (diluted); effect on differing rows 11.7 pts |
| 2 | C loses to both A and B | **Half wrong.** Loses to B decisively; indistinguishable from A (p = 0.36) |
| 3 | `name_deaccent` costs 2–5 points | **Wrong.** A −3.9, B −1.4, C +4.5 at recall@1 — no consistent sign. Subword tokenisers absorb accent variation better than assumed |
| 4 | `brand_omitted` worse under B than A | **Wrong direction, right mechanism.** It is the one mode where B's advantage vanishes entirely (both 0.917): the query has dropped a field the document still carries, so the advantage cancels rather than inverting |
| 5 | Unbranded rows underperform within B | **Refuted.** At ceiling under both variants (18/18). No confident explanation; n = 18, Wilson [0.824, 1.000] |

#### Methodological findings, for reuse

1. **A saturated metric cannot discriminate.** recall@5 was at ceiling; recall@1 separated the
   variants cleanly. Compute several k and report the one that is not saturated.
2. **Paired data demands a paired test.** 88% of lines were ties; the unpaired analysis buried
   a real effect.
3. **Report the subset where treatments differ.** When two representations coincide on part of
   the sample, the overall average understates the effect by roughly the proportion of
   coincidence.
4. **Internal consistency check that passed:** `baseline_ref` and `baseline_name` differ only
   in a field the vector path ignores, and scored within one line of each other under every
   variant.

#### Consequences

- Variant B is the representation for all subsequent work. Variants A and C stay in the
  `embedding` table — they cost nothing to retain and document the comparison.
- Headline metric for the scale-up is **recall@1**, with recall@5 reported alongside as the
  reranking-headroom indicator.
- Scale to n ≈ 100 per mode before quoting any figure externally; at n = 30 only the paired
  comparisons reach significance.
- Normalisation (lowercase, strip accents) is **not worth adding**: prediction 3 showed accent
  variation costs nothing measurable, so the second run contemplated in decision point 3 is
  cancelled.

#### Still open

- Cross-language retrieval (French query against English catalogue entry) has no corruption
  mode yet and was not measured. This was the stated trigger for reconsidering the catalogue
  rebuild in decision 007.
- Why unbranded rows sit at ceiling is unexplained. n = 18.

## 011 — Confidence gate: the top1−top2 margin, not absolute similarity

**Date:** 2026-12-06

**Context.** Milestone 4 must decide, per quote line, whether to auto-approve the match or
route it to a human. The gate sees only what can be computed without knowing the answer. It
must separate lines where the system is right *and unambiguous* from every other case.

Four outcomes, and the gate must distinguish the first from all three others:

| Outcome | n (variant B, 190 lines) | Correct gate action |
|---|---|---|
| `correct_unique` — one right answer, ranked first | 135 | Auto-approve |
| `ambiguous` — several indistinguishable candidates | 32 | Route to human |
| `absent` — product not in the catalogue | 20 | Never match |
| `wrong` — product present, wrong row ranked first | 3 | Never match |

**`ambiguous` is classed as a failure even when top-1 is one of the correct codes.** Picking
one of *m* indistinguishable candidates is wrong (m−1)/m of the time, so a correct top-1 there
is a coin that landed well, not a success.

The costs are asymmetric: routing a line to a human costs ~20 seconds; auto-approving a wrong
one sends an incorrect price to a supplier. The gate must therefore operate far out on the
precision end.

**Decision.**

1. **The gate signal is the top1 − top2 similarity margin.**
2. **Absolute top-1 similarity is not used.** It adds nothing measurable (see evidence).
3. **No threshold value is fixed.** The present evaluation set cannot support one; see
   "Still open".
4. Report **coverage at several precision targets**, not a single threshold. Which error rate
   is acceptable is the client's decision, not an engineering one.

**Evidence.** Mean score by outcome, 190 lines, variant B:

| Outcome | n | Similarity | Margin |
|---|---|---|---|
| `correct_unique` | 135 | 0.908 | **0.204** |
| `wrong` | 3 | 0.892 | 0.019 |
| `ambiguous` | 32 | 0.868 | 0.035 |
| `absent` | 20 | 0.756 | 0.045 |

Effect size (Cohen's d) for `correct_unique` against each failure group:

| Failure group | n | Similarity | Margin |
|---|---|---|---|
| `absent` | 20 | 1.66 | 1.81 |
| `ambiguous` | 32 | **0.56** | 1.93 |
| `wrong` | 3 | **0.26** | 2.36 |

Against absent products the two signals are comparable. Against ambiguity and mismatch,
similarity collapses while the margin holds — and **35 of the 55 failures are of that kind**,
outnumbering absent lines nearly two to one.

Coverage achievable with zero false positives:

| Gate | Coverage |
|---|---|
| Similarity alone | 1.1% (2 lines) |
| **Margin alone** | **15.8% (30 lines)** |
| Both signals, 2D grid sweep | 15.8% — the optimiser set the similarity threshold to the minimum value in the data, i.e. no constraint |

**Why similarity fails.** Every row in the corpus is a food product, so when a given product is
absent the nearest row is still something closely related and the top score stays high.
Generally: *in a homogeneous corpus, absolute similarity cannot detect absence, because absence
does not look like absence — it looks like a slightly worse match.*

**Why the margin also catches absence.** When nothing matches well, the leading candidates are
all mediocre *and similar to one another*, so the margin collapses there too. The margin is a
sufficient statistic for all three failure modes.

**Expectation that was wrong.** Before measuring, the stated expectation was that both signals
would be required — similarity for absence, margin for ambiguity. The 2D sweep refuted it. This
was not formally pre-registered in the manner of decision 010, but it is recorded because the
result deleted a planned component rather than adding one.

**Consequences.**
- Milestone 4 builds a single-signal gate on the margin. `top2_similarity` and `margin` are
  already persisted per line in `eval_results.parquet`.
- Absolute similarity is still recorded — it costs nothing and would be needed if the corpus
  ever became heterogeneous, which would change the argument above.
- Threshold selection must use a **split evaluation set**: choose the threshold on a tuning
  portion, report performance on a held-out portion that played no part in choosing it. A grid
  search fits a parameter, so coverage reported at a searched threshold is optimistic.
- The client-facing artifact is the coverage/precision table, not an accuracy figure.

**Rejected.**
- *A similarity threshold.* 1.1% coverage at zero errors. Unusable here.
- *A two-signal gate.* Measured; the second constraint was inactive. The simpler gate is the
  same gate.
- *Quoting a threshold or an automation percentage now.* See below.

**Still open.**
- **No threshold value is quotable at n = 190.** In the sweep, the rows for precision targets
  1.000, 0.999 and 0.990 were identical — with 30 approvals a single error drops precision to
  0.967, so 99% precision cannot be *observed* at this sample size. Distinguishing 99% from
  100% needs several hundred approvals at minimum. Revisit after scaling to n ≈ 100 per mode.
- At 0.95 precision the margin gate reaches 66.8% coverage (127 approved, 6 errors). Whether
  that trade is acceptable is a client question and the figures are not yet reliable enough to
  put it to one.
- A **relative** margin, (top1 − top2) / top1, was not tested and may behave better where
  absolute similarities differ in scale.
- `wrong` has n = 3. Its effect size (2.36) is the least reliable number in the table.

## 012 — Take LangChain's retriever interface, not its vector store

**Date:** 2026-12-06

### Context

Milestone 5 runs the pipeline as a LangGraph graph. LangGraph nodes consume
`Runnable` objects, and retrieval is one of those nodes. Two ways to get there:

1. Replace `retrieve.py` with `langchain-postgres`' `PGVector` store, which
   manages its own tables and exposes `.as_retriever()`.
2. Keep `retrieve.py`, the schema, the SQL and the query-embedding cache, and
   wrap them in a `BaseRetriever` subclass. `BaseRetriever` inherits
   `Runnable`, so the node contract is satisfied either way.

Option 1 was attempted first, on the assumption that a maintained library
beats hand-written SQL.

### Decision

Option 2. `src/supplier_quote_matcher/lc_retriever.py` exposes
`CatalogueRetriever(BaseRetriever)` over the existing `embed_queries` and
`search_vector` functions. `langchain-core` is declared as a direct
dependency because it is imported directly; `langchain-postgres` is not a
dependency of this project.

### Evidence

**The library will not install (2026-12-06).** `uv add langchain-postgres`
fails to resolve. Every published version of `langchain-postgres` pins
`pgvector<0.4`; this project already depends on `pgvector>=0.5.1`, which the
Postgres 18 / pgvector 0.8.7 server and the `register_vector` type adapters
require. No version of the pair satisfies both constraints. This is a
point-in-time observation of the resolver output, not a permanent property of
the package.

**The schema does not fit the store's model.** `embedding` has primary key
`(code, variant, model)` — three rows per catalogue item, one per text
representation. That shape is what made the decision-010 comparison possible:
variants A, B and C are queried by changing one `WHERE` clause against the
same table. `PGVector` expects one row per document with its own id column and
a JSONB metadata blob, and manages that table itself. Adopting it would mean
either abandoning the variant axis or encoding the variant in metadata and
filtering on it — which is the current schema with worse ergonomics and an
extra layer between the query and the SQL.

**Retrieval quality is not a property of the store.** What determines which
codes come back, in which order, is the chain `source_text → embedding model →
distance metric → index type`. All four are decisions this project already
owns: `variant_text()` builds the source text (decision 010 settled on
variant B), `text-embedding-3-small` is the model, `<=>` is cosine distance,
and there is deliberately no ANN index (decision 006), so search is exhaustive
and the ranking is exact. A different client library executing the same
comparison over the same vectors returns the same ordering. The store choice
is therefore plumbing, and the hand-written path was never the thing at risk.

**The wrapper does not distort the result.** For two sample queries, the codes
returned through `CatalogueRetriever.invoke()` are list-equal — identical
codes in identical rank order — to those returned by `search_vector()`
directly. Scope caveat: `CatalogueRetriever` *calls* `search_vector`
internally, so the two cannot diverge on ranking. This check rules out wrapper
bugs (dropped metadata, reordering, silent truncation to a different `k`), not
disagreement between two implementations. The genuine cross-implementation
comparison is the one the dependency conflict blocked, and it was not run.

### Consequences

- The LangGraph node contract for milestone 5 is satisfied. `invoke`, `batch`,
  `stream` and callback tracing come from `Runnable` for free.
- The schema, SQL, query-embedding cache and `use_reference` cascade stay
  under direct control, which keeps decision 010 reproducible and keeps the
  retrieval path auditable in a client-facing write-up.
- `langchain-core` is the only LangChain dependency of the retrieval layer.
  `langchain` and `langgraph` enter at milestone 5 for the agent and the graph,
  not for storage.
- `Document.page_content` currently carries the *query* text, with the code
  and similarity in `metadata`. That is deliberate — the catalogue row's text
  lives in Postgres and is fetched when needed — but it is unusual for a
  LangChain retriever and will need a comment or a change if an LLM ever reads
  these `Document` objects directly.

### Rejected

- **Downgrade `pgvector` to <0.4 to satisfy the pin.** Would break
  `register_vector` against pgvector 0.8.7 on the server and trade a working
  component for an untested one, to gain a store that does not fit the schema.
- **Reshape the schema to the store's model.** Loses the variant axis, which
  is the basis of the only retrieval decision taken so far on evidence.
- **Vendor or patch `langchain-postgres`.** Maintenance burden with no
  measurable gain, given that retrieval quality cannot differ.

### Still open

- Revisit if the pin is lifted *and* a store-only feature becomes worth having:
  hybrid (dense + lexical) search, or metadata filtering at a scale where
  hand-written SQL stops being readable.
- An ANN index (HNSW or IVFFlat) will eventually be needed if the catalogue
  grows past the point where exhaustive scan is acceptable. At that point the
  exactness argument above weakens — approximate search *can* differ between
  implementations through index parameters — and the comparison should be rerun
  rather than assumed.

## 013 — Unembeddable catalogue rows: loaded, not embedded

**Date:** 2026-12-07

### Context

An audit after a machine restart found `catalogue` holding 2,631 rows, not the
2,708 expected from 3,000 source rows minus 292 held out. The 77-row gap is the
set with unusable `product_name`, which `claude/milestone-1a-complete.md`
records as a deliberate inclusion: *"Excluded as quote sources; kept in
catalogue as realistic noise."* The loader excluded them from the catalogue
entirely. The documented intent and the implementation disagreed, and the
disagreement was never surfaced because the row-count assertion was
self-referential (see below).

### Decision

Load all 2,708 non-held-out rows into `catalogue`. Exclude rows with no
`product_name` from `embedding`, by an **explicit, asserted predicate** rather
than as a side effect of an upstream filter.

The invariant changes:

    embedding_rows = (catalogue_rows - unembeddable_rows) x variants
    7,893          = (2,708 - 77) x 3

### Evidence

**All 77 rows have a blank `product_name`.** Verified: `product_name` is null
or whitespace for 77 of 77. Many carry a brand — `Marks & Spencer` appears
~40 times, plus the aliases `M&S` and `Marks And Spencer` (relevant to the
still-open decision 008).

**Embedding them would confound decision 010.** `variant_text()` yields the
empty string for variant A, and the bare brand name for B and C. A brand name
with no product attached embeds to a vector near every query mentioning that
brand, with no product description to dilute it. Loading them would place ~40
brand-only decoys in B and C's corpus and none in A's — since A's text is
empty and unembeddable — so the variant comparison would be measuring corpus
membership, not representation. The decoys would attack specifically the brand
signal that decision 010 found to be the source of B's advantage.

**Absence is not noise.** A row with no product name cannot be retrieved by
product description under any implementation. It is not a hard case; it is a
case with no answer. Its correct channel is the exact-reference lookup, where
a supplier quoting its barcode should learn that the code exists and the
catalogue has no description for it.

**The row-count check could not have caught this.** `load_live_catalogue`
called `verify_holdout(conn, expected=len(rows))`, where `rows` is the set the
loader had just assembled. The assertion therefore confirmed that the loader
loaded what the loader intended to load — true for any filter, correct or not.
The same circularity the truth rule avoids by never parsing its own output
(1a handoff, §3.1). `expected` is now derived from the source row count and
the manifest, both independent of the loader's filter.

### Consequences

- `catalogue`: 2,631 → 2,708 rows. `embedding`: unchanged at 7,893.
- **Decisions 010 and 011 stand without re-measurement.** The embedding corpus
  is byte-identical, so recall@k, the paired tests and the margin distribution
  underlying decision 011's coverage/precision figures are all unaffected. This
  is the main reason to prefer this option over embedding everything.
- `lookup_exact_ref()` can now resolve these codes. A line whose reference hits
  an unembeddable row should report *found, no description* — distinct from both
  `absent` and a successful resolution. **This is a fourth outcome the pipeline
  does not yet model** and it needs handling in milestone 3 or 4.
- The clean `emb = cat x var` invariant is gone. Any future integrity check must
  subtract the unembeddable count, read from the same predicate the loader uses.
- A deliverable falls out for free: the list of 77 unmatchable SKUs with the
  reason. Data-quality finding, not a model limitation.
- `sql/001_schema.sql` declared `product_name TEXT NOT NULL`. That constraint
  encoded an invariant which actually originated in `generate.load_catalogue()`'s
  undocumented filter — the constraint and the filter were coupled and neither
  said so. Dropped in `sql/003_nullable_designation.sql`. Its protective role
  passes to `db.EMBEDDABLE_ROWS`, which is stronger: it catches a designation
  going missing *and* one appearing where there should be none.
- `db.py` no longer imports `generate.py`. It reads
  `data/raw/catalogue.parquet` directly through `load_catalogue_all()`, because
  catalogue membership and quote-source eligibility are different questions. The
  practical gain: a change to the loader cannot move `split_holdout()`'s input
  and therefore cannot alter the hold-out or invalidate the evaluation set. The
  cost is the parquet path appearing in two modules.
- `db.py` gained a `main()` and `__main__` guard. It had neither, so
  `python -m supplier_quote_matcher.db` exited silently — indistinguishable from
  a successful load.

### Rejected

- **Load and embed everything.** Confounds decision 010 as argued above, and
  variant A cannot embed an empty string regardless.
- **Keep the exclusion and correct the documentation.** Defensible, and nearly
  free, but it discards the reference-lookup realism for no gain. The rows exist
  in the client's catalogue; a system that denies they exist is wrong in a way a
  client would notice the first time a supplier quotes one.
- **Impute a placeholder description** (`"PRODUIT SANS DESIGNATION"`). Creates a
  synthetic cluster of ~77 mutually identical vectors — the decoy problem with
  extra steps, plus a fabricated field in reference data.
- **Store `''` rather than NULL** to satisfy the NOT NULL constraint. An empty
  string used to mean "missing" is a sentinel value, which is the antipattern
  `verify_holdout`'s sentinel check exists to forbid.
- **Split the predicate inside `generate.py`** so `load_live_catalogue` could
  call an unfiltered variant there. `load_catalogue()` feeds
  `split_holdout(df, rng, frac=0.10)`, so any change to the row count it
  returns changes which codes are held out, changes the manifest, and stops
  seed 20261204 reproducing the 190 lines decisions 010 and 011 were measured
  on. Not worth that exposure to fix a 77-row bookkeeping error.
  → Amended 2026-12-10: see decision 014.

### Still open

- The fourth outcome (*found by reference, no description*) needs a place in the
  answer-class model. Currently `unique` / `ambiguous` / `absent`.
- The ~40 `Marks & Spencer` / `M&S` / `Marks And Spencer` rows here are a clean
  worked example for decision 008's alias table, and cheap to use because none
  of them need embedding.
- `apply_schema()` applies `sql/001_schema.sql` only. `002` and now `003` are
  applied by hand, so a fresh clone gets 001 and then fails at the first load
  with a NOT NULL violation. This change turned a latent gap into a
  reproducibility break and it needs fixing before the repo is shown to anyone.
  → Resolved 2026-12-10: apply_schema() now applies every sql/ file in name
  order, and db.main() calls it before loading, so a fresh clone builds the
  full schema.


## 014 — Evaluation set: 100 lines per mode
**Date:** 2026-12-10 · **Status:** Accepted

All seven modes generate 100 lines (previously 30, or 20 for
`ambiguous_targeted` and `absent`), 700 in total, seed 20261204.
Alternatives: keep 30 (95% intervals of about ±14 points, too wide to quote);
400 (about ±4, but the `ambiguous_targeted` pool holds only 230 rows). Reason:
about ±8 points is enough to quote. Every pool holds at least 100 rows, no
source row repeats, and `held_out_codes` is unchanged. The new set contains all
190 previous lines unchanged, so results on it are not independent of decisions
010–012, while the 510 new lines are. The previous set is archived outside the
repo at `../supplier-quote-matcher-archive/generated-190-seed20261204/`, with
`SHA256SUMS`.

## 015 — Extraction input: pypdf layout-mode text
**Date:** 2026-12-11 · **Status:** Accepted

The extractor sends gpt-4.1-mini the page's text as read by pypdf in layout mode,
which keeps column gaps as runs of spaces. Alternative: plain mode, pypdf's
default. Reason: on the evaluation set, every field of every line was copied
correctly from layout text, against 97.4% from plain text drawn row by row and
70.1% drawn column by column (decision 009's two orders).

Evidence (`data/generated/extractions/results.md`):
- Run: snapshot `gpt-4.1-mini-2025-04-14`, temperature 0, prompt version 1.
  471 calls, of which 0 failed: 392,432 input and 107,228 output tokens, $0.33.
  Rerunning from the cache costs $0 and gives a byte-identical `results.json`.
- Sample: n = 157 documents / 700 lines. Layout text was identical in both
  orders for 157/157 quotes, so layout is counted once.

| All fields correct per line (Wilson 95%) | Result |
|---|---|
| layout | 100.0% [99.5–100.0] |
| plain, rows | 97.4% [96.0–98.4] |
| plain, columns | 70.1% [66.6–73.4] |

- Quantities, prices, amounts, units, quote number, date and supplier are 100%
  in all three. No line was missed, merged, split or added.
- Plain, rows: where the reference column is empty, the description's first
  words were read as a reference (18 lines).
- Plain, columns: 42 descriptions in 23 quotes moved whole to another line
  ("shifted"), and 7 references were taken from another line. By specification,
  the shifted column counts only descriptions, so it doesn't include those 7.
- The intervals are slightly optimistic, since lines on the same quote are not
  independent.
- Scope: one page template. Other supplier layouts have not been measured (see
  the parking lot).

## 016 — Operating point: 99% precision target, margin threshold 0.2826
**Date:** 2026-12-14 · **Status:** Accepted

A line without a barcode is approved automatically when its top1 − top2 margin
is ≥ 0.2826180170550594. Otherwise it goes to a person.

**How the threshold was set.** Among the margins observed on the 160 tuning
description-path lines, it is the lowest one at which the lines approved
(margin ≥ it) reach the precision target. The 510 test lines play no part.
Margins are compared with `>=`, with no tolerance. The threshold is
stored unrounded in `eval/operating_point.json`. Tests check both sides of it:
a margin equal to the threshold is approved, and a threshold one float step
higher sends the line to a person.

**Alternatives:** a 95% target (98% selects the same threshold). **Reason:**
99% was chosen on 2026-12-13, before any measurement. A wrong automatic
approval (the wrong product ordered or invoiced) costs more than a person's
check, so the gate starts strict, and the trade-off table is what a client uses
to relax it. The test lines, measured afterwards, support the choice: at 95%,
test precision on the description path was 91.5% [86.9–94.5], entirely below
the target.

Evidence (`data/generated/gate/results.md`; precision with Wilson 95%):

| Target | Threshold | Tuning, description path | Test, description path | Test, all lines |
|---|---|---|---|---|
| 0.95 | 0.1100 | 89/160 approved, 4 wrong, 95.5% [89.0–98.2] | 211/440, 18 wrong, 91.5% [86.9–94.5] | 281/510, 18 wrong, 93.6% [90.1–95.9] |
| 0.98 | 0.2826 | 25/160, 0 wrong, 100% [86.7–100] | 53/440, 1 wrong, 98.1% [90.1–99.7] | 123/510, 1 wrong, 99.2% [95.5–99.9] |
| 0.99 | 0.2826 | 25/160, 0 wrong, 100% [86.7–100] | 53/440, 1 wrong, 98.1% [90.1–99.7] | 123/510, 1 wrong, 99.2% [95.5–99.9] |

- **What the 95% row shows.** All 18 test errors at 95% were trap lines, meaning
  lines whose answer is `absent` or `ambiguous`: 13 absent, 4 from
  `ambiguous_targeted`, and 1 `name_case` line whose answer is ambiguous. Trap
  lines are 32.5% of description-path lines in tuning (52/160) and 40.9% in
  test (180/440). Counting only the two trap modes, the figures are 25% and 36%.
  The set was built to test exactly these lines, so these rates are not a
  production estimate.
- **What the threshold rests on.** The 98% and 99% targets pick the same point,
  which is the lowest threshold with no errors on tuning (25/160, lower bound
  86.7%). On unseen lines, the support is the test result: 52 of 53 correct,
  98.1% [90.1–99.7]. This set cannot confirm a precision of 99% or more, even
  with no errors: that needs about 380 error-free approvals (Wilson lower bound
  ≥ 0.99 at n = 381).
- **Barcode path.** 70/70 test barcodes were approved, all correct. This only
  shows that the barcode path works mechanically: generated barcodes are always
  right, so it says nothing about real suppliers' barcodes (see decision 017).
- **The one error.** Q-2026-0151/3 reads "Bull's Eye Original (Bull’s Eye)".
  That product is held out of the catalogue. The line was approved as "Bull's
  Eye BBQ Sauce" (similarity 0.7317, next 0.4483), with a margin of 0.28344,
  just 0.0008 above the threshold. The threshold was deliberately not moved: it
  was chosen on tuning, and tuning it on a test error would make the test
  figures optimistic.
- **The cost of the stricter target.** Moving from 95% to 99% sends 158 more
  test lines to a person (281 → 123 approved) and prevents 17 errors (18 → 1).
- **What extraction cost.** Description-path recall@1 on the 170 scorable
  tuning lines is 0.8734 from extracted text, the same as from the archived
  generator text. Only 1 text differs, an emoji removed by `printable()`. Four
  ambiguous lines changed their top-1 between two exactly tied twins, because
  ties are now broken by code in the SQL (Q-2026-0067/1, 0112/5, 0119/3,
  0142/2). Both codes in each tie are correct answers, so recall doesn't move.
  A mutation test checked that recall@1 responds to the extracted text:
  swapping two correct lines' descriptions in memory lowered it by exactly
  2/170.
- Rerunning at $0 gives byte-identical results; both `eval/` files are read
  back and checked, never rewritten.

## 017 — Barcode guard (top-5 agreement) and GTIN-14 normalisation
**Date:** 2026-12-14 · **Status:** Accepted

A barcode found in the catalogue is approved automatically only if that
product is among the top 5 description-path candidates for the line's
description. If it isn't, the line goes to a person with the reason "barcode
disagrees with description". A barcode not in the catalogue goes to a person,
as does a barcode whose product has no description. Alternatives: trust the
barcode alone, or require agreement at top 1. Reason: k = 5 rests on
judgement, not on these measurements. It was fixed before measuring, and it
stays: the barcode is the stronger evidence, so the description only has to be
compatible with it. These rank measurements don't separate top-1 from top-5. On the
108 tuning unique-answer lines from `baseline_name`, `name_case`,
`name_deaccent` and `brand_omitted` (unaltered descriptions, or descriptions altered by letter case, accents or a
missing brand), the true
product was rank 1 for 107 (99.1% [94.9–99.8]) and in the top 5 for all 108
(100% [96.6–100]). Per mode, rank 1 was 100% except `name_deaccent`, 27/28.
Which rule is better depends on how often real barcodes are wrong, and how.
Synthetic data can't measure that, so it belongs in the client conversation.

For context, both rules on the same lines and swaps:

| Rule | Swaps missed (tuning) | Swaps missed (test) | Correct barcodes blocked |
|---|---|---|---|
| Top-5 (chosen) | 5/2970 | 9/6930 | 0/30 tuning, 0/70 test |
| Top-1 | 0/2970 | 0/6930 | 2/30 tuning, 2/70 test (1 of the 4 is an exact tie) |

Top-1 would have caught every swap, at the price of sending 4 correct barcodes
to a person. This comparison was made after the fact and did not change k: on
these numbers, choosing between the two is a choice about which kind of error
matters more, and switching rules after seeing the test lines would bias the
test figures.

This sits in tension with decision 016, which starts the gate strict: by that
logic top-1 is the stricter guard, and on these numbers it costs 4 checks per
100 barcode lines. On a client's own quotes, whose descriptions are likely
messier than these, measure top-1's cost first and propose it if that cost is
acceptable.

Evidence (`data/generated/gate/results.md`):
- **Correct barcodes wrongly blocked:** 0/30 in tuning and 0/70 in test
  [Wilson 0.0–5.2].
- **Swap test.** In memory, at no API cost, each barcode line was given every
  other barcode line's barcode, skipping twins. Swaps caught: 2965/2970 in
  tuning and 6921/6930 in test. Lines whose every swap was caught: 25/30
  [66.4–92.7] and 61/70 [77.3–93.1]. The intervals are on lines, not swaps,
  because each line appears in about 99 swaps.
- **The 14 misses.** All are at rank 3–5.
  - 4 are two mirrored pairs of sibling products ("Chocolate Fudge Cake" /
    "Clotted cream fudge"; two Doritos Nacho Cheese products). Their names
    differ, so brand aliasing (decision 008) would not make them twins.
  - 6 are weak candidates, with similarity 0.43–0.57.
  - 4 are other products from the same brand, with similarity 0.67–0.74
    (Pringles, and three Marks & Spencer products).
- **Routes with no lines.** "Barcode not in catalogue", "barcode found, no
  description" and "barcode disagrees with description" had 0 lines in this
  data. Unit tests are their only coverage.

**GTIN-14 normalisation.** The milestone-2 handoff said lookup used GTIN-14
normalisation. It didn't: `lookup_exact_ref()` was a plain string match. Now
the exact string is tried first. If that fails, the code is padded to 14
digits, but only when it is digits only, has a GTIN length (8, 12, 13 or 14)
and passes the GS1 check digit. Anything else is compared as an exact string.
On load, the run fails if two catalogue codes become equal after
normalisation (none do). 0 lookups needed normalisation in this data, so it
is unit-tested but not measured.

9 of the 2,708 catalogue codes fail the check. All 9 have 8 digits. Expanded
as UPC-E, 5 give a UPC-A with a valid check digit (00132927, 00222535,
00301019, 00312422, 00335033). The other 4 (00013029, 00018097, 00031858,
00138679) fail both checks. All 9 are left as exact strings, so a supplier
quoting the 12–14-digit form of one of the UPC-E five goes to a person.

**Limitations, not changed (parked).** The guard checks only rank, not the
size of the gap. Random swaps are easier to catch than real mistakes, such as
the right product in the wrong size, so the swap test flatters the guard.
8 of the 14 misses are other products from the same brand, the mirrored pairs
included. A likely cause, not tested: variant B puts the brand in the text, so
same-brand products crowd a line's top 5.

## 018 — HTTP API: one uploaded PDF, paid calls off, API key, synchronous
**Date:** 2026-12-16 · **Status:** Accepted

`POST /quotes` takes one PDF as a multipart upload (field `file`) and returns,
per line, the same decision `match` makes in batch, at the stored operating
point. Proven on all 314 PDFs: 1,400 lines, 0 differences in route, path or
code, $0.

- **Input: an upload.** Alternatives: a file path, a URL to fetch, or JSON
  with already-extracted text (moves extraction out of the API). Reason: n8n
  sends the file it holds, and the service reads nothing it wasn't given.
- **Paid calls off by default** (`API_ALLOW_PAID=false`). An uncached
  extraction or uncached query texts return 402 with the cost estimate, and
  no client is built. Alternative: pay on demand under a cap. Reason: the
  project has an $8 cap, and a loop in a workflow should not be able to spend it.
- **An API key** on `/quotes` (`X-API-Key`, compared in constant time).
  Alternatives: no auth on localhost, or OAuth. Reason: the service will sit
  behind n8n on a network; a shared secret is the least that is enough.
- **Interactive docs open:** `/docs` and `/openapi.json` need no key (the
  schema holds no secrets); requests from the docs page send the key through
  Authorize. `/health` is open too.
- **Synchronous, one PDF per request.** Alternative: a job queue with
  polling. Reason: a quote takes seconds, and at one quote per incoming email
  a queue adds a second moving part for no gain. Revisit for multi-page
  documents or higher volume.

Limitations, accepted:
- **Single page only.** Extraction reads page 1 (`read_texts`), so a
  multi-page PDF is refused (422) rather than silently truncated.
- **No OCR.** A PDF without a text layer is refused (422). OCR stays out of
  scope.
- **The size limit runs after the upload is received.** `MAX_UPLOAD_MB` is
  checked in the handler; an outer limit belongs to the Docker/proxy piece.
- **Concurrent paid requests.** Two simultaneous paid requests for the same
  new PDF can both pay; the cache write is atomic, so nothing is corrupted,
  and paid calls are off by default.

## 019 — Containers: the API image, n8n in this compose, two mounts
**Date:** 2026-12-16 · **Status:** Accepted

`docker compose up -d --build` starts `db`, `api` and `n8n`, each published on
the host's 127.0.0.1 only (5432, 8000, 5678). Inside the network, services use
service names: n8n calls `http://api:8000`, the API reaches `db:5432`. Proven:
all 314 PDFs through the container, 1,400 lines, 0 differences in route,
path, code, barcode code or reason against `decisions.jsonl`, $0.

- **Image: two stages, editable install at `/app`.** A pinned Python 3.13.18
  slim and uv 0.13.7, both pinned by digest; `uv sync --frozen --no-dev`,
  dependencies before code; no uv in the final stage; non-root user.
  Alternative: one stage, or a non-editable install. Reason: `match`, `db`
  and `generate` find `eval/` and `data/` via `Path(__file__).parents[2]`,
  which is `/app` only while the code stays in `/app/src`.
- **n8n in this compose.** Alternative: keep it in the separate n8n-workflows
  stack and join networks. Reason: one command starts the whole demo from a
  fresh clone, and n8n reaches the API by service name. It has its own
  volume (`n8n_data`) and no `env_file`, so it never sees the OpenAI key or
  the database password. With a client, n8n is usually their existing
  instance; the API would then be a separate service it calls, with the same
  contract.
- **Mounted: only what the API reads from git-ignored paths.**
  `data/generated/manifest.json` read-only (`verify_holdout` reads
  `held_out_codes` on every request) and `data/generated/extractions/cache/`
  read-write (cached extractions; written only when paid calls are allowed).
  Both use `create_host_path: false`, so a missing path stops `up` instead of
  becoming an empty root-owned folder. Alternative: mount all of
  `data/generated/`. Reason: the container can touch only what it needs.
  `eval/` is tracked, so it is in the image.
- **Container user uid/gid 1000** (build args), matching the host user, so
  cache files written in the container stay the host user's. Alternative:
  `user: ${UID}` at runtime. Reason: bash does not export `UID`.
- **Bind host is an argument** (`--host`, default 127.0.0.1); the image's
  `CMD` passes 0.0.0.0. Alternative: an `API_HOST` setting. Reason: a setting
  can come from `.env`, which would widen host runs.
- **`db.connect` gets a 5 s connect timeout**, so `/health` and the health
  check (Python `urllib`, no curl) fail fast instead of hanging.
- **`db` pinned by digest** to the `pg18` image already in use, not an
  upgrade.

Limitations, accepted:
- **`api` gets the whole `.env`** via `env_file`, including variables it does
  not need (`N8N_ENCRYPTION_KEY`, for one). Acceptable locally; in a client
  deployment each service would get only its own variables.
- **Still no outer upload-size limit** (decision 018): no proxy in front.
- **Another host uid** needs a rebuild with `--build-arg UID=…`.
- **Port 5678** is shared with the n8n-workflows stack: one at a time.
- **Image size 837 MB**, because the image installs the full lock: pyarrow +
  pandas + numpy (~316 MB) are probably unused by the API's request path. An
  API-only dependency group waits until after the freeze.

## 020 — n8n workflows: intake, a separate review form, alerts
**Date:** 2026-12-17 · **Status:** Accepted

Two workflows plus alerts, exported to `n8n/workflows/` (setup in
`n8n/README.md`). **Quote intake:** Gmail trigger → skip emails already seen →
`POST /quotes` → one row per quote and one per line in the Google Sheet → one
review email per quote that has lines for a person. **Quote review:** a Form
Trigger with a hidden `message_id` → the quote's waiting lines from the sheet
→ a form built from JSON, one drop-down per line → decisions written back by
`line_key`. **Error alerts:** the error workflow of the other two; it emails
the failed node and error.

- **Review is a separate workflow, started from a link.** Alternative:
  send-and-wait, or a Wait node in form mode, inside intake. Reason: in n8n
  2.49.5 neither can build its fields from data; the Form node can (Define
  Form: Using JSON), but only after a Form Trigger. The pending state lives in
  the sheet (`outcome = awaiting review`), so nothing waits inside n8n and
  reviews survive restarts.
- **Five outcomes:** `approved automatically`, `awaiting review`, `approved by
  a person` (candidate 1), `corrected` (candidate 2 or 3), `no match`.
  Alternative: approved/rejected only. Reason: corrected records that the
  search's first choice was wrong; the gate did its job by sending the line to
  a person. Keeping it distinct lets us measure later where the ranking fails.
- **Refused documents: an email with the API's reason.** Two tries, 5 s
  apart. Alternative: retry only 5xx. Reason: n8n's retry can't tell the
  status codes apart, and retrying a deterministic refusal (402, 413, 415, 422)
  costs nothing while paid calls are off.
- **Deduplication on the Gmail message ID, before the API.** Alternative:
  after the sheet writes. Reason: a quote is processed at most once, never
  twice; a failure after the dedupe step is not retried, and the alert
  workflow reports it.
- **Sheets cell format "Let n8n format"** (`RAW`). Alternative: "Let Google
  Sheets format". Reason: Sheets would read `00123` as the number 123;
  `RAW` keeps identifiers as text. Prices arrive as decimal strings, so they
  are converted with `Number()` explicitly to land as numbers.

Limitations, accepted:
- **The review link points to `localhost:5678`.** It works only on the
  machine running n8n. A client deployment needs a reachable URL and sign-in
  on the form.
- **`decided_by` is `review form`**, not a person: the form has no sign-in.
- **Google tokens expire 7 days** after sign-in while the OAuth app is in
  Testing mode.
- **Unreadable lines are only counted** (`unconvertible` on the `quotes`
  tab); they get no row and no review.
- **Supplier text inserted into the HTML emails is not escaped.**
- **Only the first attachment of an email is processed**; further PDFs are
  ignored without notice.
- **A failure after deduplication can leave a quote partly written.** The
  alert names the run, and the quote is finished by hand.
- **If two people submit the same review, the last submission wins.**

## 021 — Quote intake shares the demo inbox: it ignores mail labelled `triage` and mail the account sends itself
**Date:** 2026-12-18 · **Status:** Accepted

The demo inbox is shared with a second workflow, an inbox-triage demo. Two Gmail
triggers polling one inbox can both match the same email (a customer email sent to
the triage address with a PDF attached, for one). A trigger can also read mail the
system sent: n8n 2.49.5's Gmail trigger skips mail that is sent but not in the
inbox, but mail the account sends to its own address (review requests, refusals,
alerts) is in both. Triage mail is defined once, by a Gmail filter that labels mail
to `toinedev.demo+triage@gmail.com` (setup in `n8n/README.md`). Quote intake
searches `has:attachment filename:pdf -label:triage -from:me`; the triage workflow
searches `label:triage -from:me`. Checked on 2026-12-18: before the change, an
email to the +triage address with a 12-page PDF produced a refusal email from
Quote intake (the overlap was real). After it, the same kind of email produced no
Quote intake execution, and a single-page quote sent to the plain address was
processed as before and did not get the `triage` label.

- **The label defines the route, in one place.** Both workflows refer to the
  label, so changing the route means changing the filter only. Alternative: an
  exclusion-only search in the triage workflow. Reason: the definition of a quote
  would live in two searches and drift, and triage would read every other email,
  Google security alerts included.
- **Exclusive by construction.** Quote intake requires the label absent, triage
  requires it present, so no email can match both.
- **`-from:me` in both searches.** Reason: it prevents a loop. No system email
  carries a PDF today, but if one did (the original quote attached to the review
  email, for one), Quote intake would process it and send another review email
  indefinitely: each email has a new message ID, which the dedupe step does not
  catch.
- **One Google account.** Alternative: a second account for triage, which would
  isolate the two workflows completely. Reason: it adds two credentials and a
  second set of 7-day tokens to reconnect, for no gain in what the demo shows.
- **Two workflows, not one intake with a Switch.** Alternative: one intake
  workflow routing each email to quote or triage handling, the right shape when
  routing needs judgement. Reason: here the address decides the route, so no
  judgement is needed, and it would rebuild the tested Quote intake during the
  scope freeze (parking lot).

Limitations, accepted:
- **Test quotes must come from an address other than the demo account**
  (`-from:me`).
- **The Gmail filter lives outside the repo.** It is set up by hand
  (`n8n/README.md`).
- **Adding the label by hand to an older email triggers nothing.** The trigger
  only asks Gmail for mail newer than its last check.
- **A quote with the +triage address in Cc goes to triage.** Checked on
  2026-12-18: an email to the plain address with the +triage address in Cc got
  the `triage` label, and Quote intake did not process it. Such a quote is not
  lost: it goes to the triage workflow instead of Quote intake.

## 022 — Publish the catalogue, the extraction cache and the gate outputs
**Date:** 2026-12-20 · **Status:** Accepted · Partly supersedes 007 ("not committed")

An audit on 2026-12-20 cloned the repo fresh. 124 of 130 tests passed; 6 tests did
not pass (1 failure, 5 errors), all because of the missing
`data/raw/catalogue.parquet`. Given the catalogue, the generated data (manifest,
quotes, PDFs) rebuilt byte-identical at $0, and so did the extractions, but only
because the extraction cache was present: without it, extraction needs a paid run
($0.33–0.53) whose results are not identical. That is the reason for committing the
cache. The embeddings live in the database: a new paid embedding run would not be
bit-identical, so the exact operating-point check in `match` would stop it.

- **Commit the catalogue, the extraction cache and the gate outputs; do not publish
  the database.** Exactly `data/raw/catalogue.parquet`, `data/generated/extractions/cache/`
  and `data/generated/gate/`, with a README in each data folder; nothing else under
  `data/`. The README will say the gate figures come from the author's run and point to
  the committed outputs. Reason: the catalogue cannot be re-selected identically from
  today's source (`LIMIT 3000` without `ORDER BY` on a dataset that changes daily); the
  cache makes the extraction figures reproducible at $0; committed gate outputs let
  every figure point to a file.
- Alternative: a download step from a release asset. Reason: it needs the network and
  adds moving parts.
- Alternative: a rebuild script. Reason: it would select different rows, and every
  figure would change.
- Alternative: skip the 6 tests on a fresh clone. Reason: the suite would be green, but
  nothing would run.
- Alternative: publish a vector export. Reason: about 50 MB plus new code, during the
  scope freeze (parking lot).

Limitations, accepted:
- **The gate figures cannot be reproduced from a fresh clone** without the author's
  database. They can be checked against the committed `data/generated/gate/` files.

Checks:
- **2026-12-20, at `3cf9df5`:** a fresh clone passed 134 of 134 tests, and the generated
  data and extractions rebuilt byte-identical, at $0, without a `.env`.
- **2026-12-21, at `35a7c5e`:** the README's "Running it" on a fresh clone, steps 1–5 as
  written: 138 of 138 tests, rebuild byte-identical, catalogue embedding $0.0023 (33
  requests), and the same decisions as `decisions.jsonl` for Q-2026-0001 (5 of 5; every
  vector line at least 0.17 below the threshold). A first attempt at `26c8645` stopped at
  the Docker build on an unrelated bug (LICENSE not copied), fixed in 35a7c5e.
