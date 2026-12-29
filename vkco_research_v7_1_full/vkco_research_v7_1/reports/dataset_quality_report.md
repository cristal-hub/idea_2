# Dataset quality report — VKCO canonical dataset (origin/main @ 6963304)

## Inventory

| Item | Count |
|---|---:|
| MAIN tick files | 515 |
| .partial tick files (excluded from runs) | 5 |
| Candle files | 509 |
| TOTAL tick rows (MAIN) | 22350359 |
| TOTAL EXCHANGE rows (trading stream) | 22344566 |
| Classification | {"VALID": 479, "NO_CANDLES": 6, "VALID_WITH_FLAGS": 30} |

## Previously flagged dates — re-verified

All six dates (2025-06-12, 2025-11-04, 2025-12-31, 2026-01-02, 2026-01-07,
2026-10-25) remain **DEALER_ONLY**: tick files contain 0 EXCHANGE rows and
no candle files exist. They are excluded from both NORMALIZED and STRICT
runs. The five .partial.csv files were not mixed into any run.

## Chronology

30 MAIN days contain timestamp-order violations (large prints
interleaved out of file order — a re-download artifact).  The engine's
documented load path performs a stable sort by timestamp (file order kept
WITHIN equal timestamps; no market order is invented).  STRICT runs
exclude these days; NORMALIZED runs keep them.  509 days contain
same-timestamp groups with >1 distinct price — irreducible ambiguity.

## Missing weekdays (exchange holidays, not data gaps)

2024-12-31, 2025-01-01, 2025-01-02, 2025-01-07, 2025-05-01, 2025-05-09, 2026-01-01, 2026-11-04
