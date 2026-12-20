# data/generated/

Most of this folder is rebuilt from the catalogue and is not committed. Two parts are
committed, because they cannot be rebuilt for free or exactly.

## Committed

- `extractions/cache/`: the recorded gpt-4.1-mini answers for the quote extraction,
  one JSON file per request. With the cache present, `extract` makes no API call,
  costs $0 and gives identical results.
- `gate/`: the outputs of `match` (`decisions.jsonl`, `results.json`, `results.md`).
  The gate figures in the README come from these files. Producing them again needs the
  catalogue embeddings in the author's Postgres database, which is not published, so a
  fresh clone cannot rerun `match` (decision 022).

## Rebuilt ($0, byte-identical)

Run in this order:

```sh
uv run python -m supplier_quote_matcher.generate   # manifest.json, quotes/
uv run python -m supplier_quote_matcher.render     # pdfs/
uv run python -m supplier_quote_matcher.extract    # extractions/ (from the cache, no --pay)
```

## Licence

Everything here is derived from Open Food Facts data and is shared under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/)
(contents: [DbCL 1.0](https://opendatacommons.org/licenses/dbcl/1-0/)), like
`data/raw/catalogue.parquet` (see `data/raw/README.md`). It is not covered by the MIT
licence in the repository root, which covers the code only.

Contains information from Open Food Facts (https://world.openfoodfacts.org), made
available under the Open Database License (ODbL).
