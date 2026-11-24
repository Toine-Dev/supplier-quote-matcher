# supplier-quote-matcher

Matches lines from supplier quotes and order documents against a product
catalogue, with a confidence gate that routes uncertain matches to a human
for approval.

> **Status:** early development. Project skeleton, typed configuration,
> local Postgres + pgvector, and smoke tests in place.

## Requirements

- [uv](https://docs.astral.sh/uv/), which installs Python and the dependencies
- Docker with the Compose plugin (Docker Engine on Linux/WSL2, or Docker Desktop)
- An OpenAI API key

## Setup

```bash
# 1. Install the Python dependencies
uv sync

# 2. Create your local configuration, then fill in
#    OPENAI_API_KEY and POSTGRES_PASSWORD (see the comments in the file)
cp .env.example .env
chmod 600 .env

# 3. Start the database (Postgres 18 + pgvector; data kept in a Docker volume)
docker compose up -d
docker compose ps        # wait until the status shows (healthy)

# 4. Check that everything works
uv run python -m supplier_quote_matcher.smoke      # OpenAI chat + embeddings
uv run python -m supplier_quote_matcher.db_smoke   # database + vector search
```

## Everyday commands

| Task | Command |
|---|---|
| Stop the database (keeps the data) | `docker compose stop` |
| Start it again | `docker compose start` |
| Show the database logs | `docker compose logs db --tail 20` |
| Open a SQL prompt | `docker compose exec db psql -U sqm -d sqm` |

> ⚠️ `docker compose down -v` deletes the database volume and all its data.

## Design decisions

See [docs/decisions.md](docs/decisions.md).
