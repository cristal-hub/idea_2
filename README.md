# VKCO Intrabar Research Engine

Research-only historical replay for VKCO_TQBR. No broker connection and no live order functionality.

## Run (Python 3.11, standard library only)

    py -3.11 -m unittest discover -s tests -v
    py -3.11 run_backtest.py

Outputs: reports/latest_intrabar/ (summary JSON, event trace JSON, trades CSV).

## Implemented

- Incremental preview/commit calculations for SuperTrend 20/4, SuperTrend 10/3, and MACD 12/26/9.
- MST and MACD permissions may arrive in either order; BST UP must occur after both.
- BST UP before readiness is ignored; MST DOWN or MACD bearish cross resets accumulated permissions.
- Entry is deferred until the next unambiguous timestamp, using that trade price plus configured slippage.
- Initial stop is the BST line at the entry event, never MST.
- Initial BST stop exit, commission and slippage accounting per share.
- Identical rows are retained. Multi-price same-timestamp batches update range only; no invented intrabatch order, signal, fill or stop execution.

## Explicit limitations

1. Only the supplied three test days are available. First 150 tick-built minutes are excluded from entries as a short warm-up; this is not equivalent to loading long prehistory.
2. T-Invest is a trade tape, not historical best bid/ask. Fill is a research assumption, not a guaranteed executable quote.
3. Breakeven and trailing-stop lifecycle are not implemented in this first increment. They must be added after the exact approved B-profile rules are verified.
4. The engine is not yet a profitability validation. Inspect event traces and compare key timestamps with terminal observations first.
