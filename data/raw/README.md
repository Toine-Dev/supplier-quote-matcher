# data/raw/

`catalogue.parquet` is the product catalogue every quote line is matched against:
3,000 products, four columns (`code`, `product_name`, `brands`, `categories`).
`code` is text: leading zeros matter.

## Source

Open Food Facts, through its Parquet export on Hugging Face
(`openfoodfacts/product-database`, file `food.parquet`), snapshot of 2026-08-20.

## How the 3,000 products were selected

Products sold in France (`list_contains(countries_tags, 'en:france')`), then
`LIMIT 3000` with no `ORDER BY`. That is a convenience sample, not a random one: all
codes fall in the 000–004 prefix range (decision 007 in `docs/decisions.md`).

The same query run on today's export would not return the same rows. Without
`ORDER BY`, the rows returned depend on how the file is laid out, and Open Food Facts
publishes a new export every day. This frozen copy is therefore the reference: every
figure in this repository was measured against it.

## Licence

`catalogue.parquet` is an extract of Open Food Facts. The database is available under
the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/),
and its individual contents under the
[Database Contents License (DbCL) 1.0](https://opendatacommons.org/licenses/dbcl/1-0/).
This extract is shared under the same terms. It is not covered by the MIT licence in
the repository root, which covers the code only.

Contains information from Open Food Facts (https://world.openfoodfacts.org), made
available under the Open Database License (ODbL).
