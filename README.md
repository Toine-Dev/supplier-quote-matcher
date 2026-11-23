# supplier-quote-matcher

Matches lines from supplier quotes and order documents against a product
catalogue, with a confidence gate that routes uncertain matches to a human
for approval.

> **Status:** early development. Project skeleton, typed configuration
> and smoke test in place.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env    # then add your OpenAI API key
chmod 600 .env
uv run python -m supplier_quote_matcher.smoke
```

## Design decisions

See [docs/decisions.md](docs/decisions.md).
