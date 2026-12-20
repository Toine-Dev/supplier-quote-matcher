# Matching and gate results

Split: 190 tuning + 510 test. Variant B, guard top-5, model text-embedding-3-small.

## Trade-off (threshold chosen on tuning vector path only)

The description (vector) path leads: the threshold is chosen there, and synthetic barcodes cannot be wrong. Approved = approved/lines; precision with Wilson 95%.

| Target | Threshold | Tuning vector approved | wrong | precision | Test vector approved | wrong | precision | Test all approved | wrong | precision |
|---|---|---|---|---|---|---|---|---|---|---|
| 0.95 | 0.1100 | 89/160 | 4 | 95.5% [89.0–98.2] | 211/440 | 18 | 91.5% [86.9–94.5] | 281/510 | 18 | 93.6% [90.1–95.9] |
| 0.98 | 0.2826 | 25/160 | 0 | 100.0% [86.7–100.0] | 53/440 | 1 | 98.1% [90.1–99.7] | 123/510 | 1 | 99.2% [95.5–99.9] |
| 0.99 | 0.2826 | 25/160 | 0 | 100.0% [86.7–100.0] | 53/440 | 1 | 98.1% [90.1–99.7] | 123/510 | 1 | 99.2% [95.5–99.9] |

## Test lines at the 99% operating point

| Path | Lines | Auto | Errors | Coverage | Precision [Wilson 95%] |
|---|---|---|---|---|---|
| all | 510 | 123 | 1 | 24.1% | 99.2% [95.5–99.9] |
| barcode | 70 | 70 | 0 | 100.0% | 100.0% [94.8–100.0] |
| vector | 440 | 53 | 1 | 12.0% | 98.1% [90.1–99.7] |

- absent lines not auto-approved: 79/80
- ambiguous lines not auto-approved: 100/100
- lookups resolved only by GTIN-14 normalisation: 0

| Reason | Lines |
|---|---|
| barcode disagrees with description | 0 |
| barcode found, no description | 0 |
| barcode not in catalogue | 0 |
| low margin | 387 |

Test lines by mode at the 95% target:

| Mode | Lines | Auto | Correct | Wrong auto | To a person |
|---|---|---|---|---|---|
| absent | 80 | 13 | 0 | 13 | 67 |
| ambiguous_targeted | 80 | 4 | 0 | 4 | 76 |
| baseline_name | 70 | 51 | 51 | 0 | 19 |
| baseline_ref | 70 | 70 | 70 | 0 | 0 |
| brand_omitted | 70 | 46 | 46 | 0 | 24 |
| name_case | 70 | 46 | 45 | 1 | 24 |
| name_deaccent | 70 | 51 | 51 | 0 | 19 |

Test lines by mode at the 99% target:

| Mode | Lines | Auto | Correct | Wrong auto | To a person |
|---|---|---|---|---|---|
| absent | 80 | 1 | 0 | 1 | 79 |
| ambiguous_targeted | 80 | 0 | 0 | 0 | 80 |
| baseline_name | 70 | 19 | 19 | 0 | 51 |
| baseline_ref | 70 | 70 | 70 | 0 | 0 |
| brand_omitted | 70 | 10 | 10 | 0 | 60 |
| name_case | 70 | 10 | 10 | 0 | 60 |
| name_deaccent | 70 | 13 | 13 | 0 | 57 |

## Guard test (swapped barcodes, non-twin, in memory)

| Split | Barcode lines | Swaps caught | Lines with every swap caught | Correct barcodes wrongly blocked |
|---|---|---|---|---|
| tuning | 30 | 2965/2970 | 25/30 [66.4–92.7] | 0/30 [0.0–11.4] |
| test | 70 | 6921/6930 | 61/70 [77.3–93.1] | 0/70 [0.0–5.2] |

Intervals are on lines, not swaps: each line appears in many swaps.

## What extraction cost (tuning lines, vector-only recall@1)

- extracted text: 0.8734 (n = 170 scorable)
- archived generator text: 0.8734 (n = 170 scorable)
