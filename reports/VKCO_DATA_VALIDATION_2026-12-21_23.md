# VKCO market-data validation — 2026-12-21 to 2026-12-23

Validated against the files committed on `main` at commit `925f155`.

## Summary

- Instrument: `VKCO_TQBR`
- Instrument UID: `b71bd174-c72c-41b0-a66f-5f9073e0d1f5`
- Trade source: all rows are `EXCHANGE`
- Tick timestamps: UTC (`TRADE_TS`, ISO-8601 with `Z`)
- MOEX candle timestamps: naive local timestamps; observed alignment is UTC + 3 hours (Moscow time).
- Total ticks: 173,535
- Total MOEX one-minute candles: 3,004
- Every minute containing T-Invest trades maps to exactly one MOEX candle; every candle in these files has at least one tick.
- After sorting trades by timestamp, tick-derived volume equals MOEX candle volume in every minute, and tick-derived high/low equal candle high/low in every minute.

## Per-day results

| Date | T-Invest ticks | MOEX candles | Tick minutes matched | Exact volume matches | Exact high/low matches |
|---|---:|---:|---:|---:|---:|
| 2026-12-21 | 84,330 | 1,004 | 1,004/1,004 | 1,004/1,004 | 1,004/1,004 |
| 2026-12-22 | 52,733 | 1,005 | 1,005/1,005 | 1,005/1,005 | 1,005/1,005 |
| 2026-12-23 | 36,472 | 995 | 995/995 | 995/995 | 995/995 |

Observed tick time ranges (UTC):
- 2026-12-21: 03:59:59.635646Z — 20:49:56.612Z
- 2026-12-22: 03:59:39.087061Z — 20:49:58.227Z
- 2026-12-23: 03:59:35.463978Z — 20:49:54.023Z

## Data-quality findings

1. **The downloaded trade files are not chronologically sorted.** Out-of-order row counts in original file order were 5,636; 3,381; and 2,204 respectively. The engine must sort by parsed `TRADE_TS` before replay.
2. **There are repeated identical records.** Repeated rows beyond the first identical occurrence: 3,691; 2,375; and 1,625. The archive has no unique trade sequence/id field. These rows must NOT be deduplicated automatically: they may represent distinct executions with indistinguishable exported fields.
3. **Multiple prices can share one timestamp.** Timestamp groups containing more than one distinct price: 3,370; 2,437; and 1,514. The archive does not provide a sequence number to establish the order of those trades. Stable sorting by timestamp preserves file order for ties, but does not prove that tied rows are in exchange execution order.
4. **Open/close ambiguity is limited to tied timestamps.** After stable timestamp sorting, candle high and low match exactly for every minute. Candle open is present among prices at the earliest timestamp of every minute, and candle close is present among prices at the latest timestamp of every minute. A small number of sorted-first/sorted-last values differ from the candle open/close because multiple prices share the same timestamp. The engine must not pretend that sub-timestamp order is known.
5. Candle time gaps (minutes with no candle/trade) are present. They are not missing-data mismatches: the tick and candle sets have the same minute coverage. Do not synthesize empty trade bars without an explicit indicator policy.

## Consequences for INTRABAR replay

- Convert `TRADE_TS` from UTC to Europe/Moscow (UTC+03:00 for these dates) before joining to MOEX candle minutes.
- Sort all tick rows by timestamp; preserve all rows, including identical-looking rows.
- Treat all rows with exactly the same timestamp as an **ambiguous timestamp batch**. Do not claim a known price sequence inside that batch. The replay design must specify a deterministic batch policy and mark any signal whose trigger depends on the unknown within-batch order as ambiguous.
- Use actual tick prices to update the forming minute's high/low/last only where event order is known. Do not use future minute OHLC values to trigger intrabar signals.
- Initial protective stop remains the BST line (SuperTrend 10/3) captured at the entry event, not MST.
- T-Invest archive is an anonymized trade tape, not a historical bid/ask order book. It can validate trade-price signal timing, but by itself cannot prove a fill at the executable ask/bid or queue position.

## Validation status

**Suitable for a carefully qualified trade-tape replay after implementing explicit same-timestamp handling. Not sufficient to claim exact exchange event ordering or executable bid/ask fills.**

No strategy backtest or profitability result was run as part of this data validation.
