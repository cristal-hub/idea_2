# first_divergence_report — day 2026-08-25

- engine dir: `C:\Users\Cristal\Desktop\idea_2-git\vkco_robust_research_v6_2_2\engine`
- indicator source: ref=`v61_engine` v7=`v61_engine`
- reference path sim: `C:\Users\Cristal\Desktop\idea_2-git\vkco_robust_research_v6_2_2\engine\sim.py`
- v7 path sim: `C:\Users\Cristal\Desktop\idea_2-git\vkco_robust_research_v6_2_2\engine\sim.py`
- **FIRST DIVERGENCE: none** (`None`)
  - reference V6.2.2: `None`
  - actual V7: `None`

| Stage | original V6.2.2 path | V7 path | match |
|---|---:|---:|---|
| csv_rows | 56820 | 56820 | OK |
| npz_rows | 56820 | 56820 | OK |
| batches | 27830 | 27830 | OK |
| ticks | 56820 | 56820 | OK |
| candle_rows_warmup_total | 10047 | 10047 | OK |
| warmup_days_count | 10 | 10 | OK |
| mst_up_flips | 1 | 1 | OK |
| bst_up_flips | 1 | 1 | OK |
| macd_crosses | 142 | 142 | OK |
| signal_count | 0 | 0 | OK |
| trade_count | 0 | 0 | OK |
| opened | 0 | 0 | OK |
| closed | 0 | 0 | OK |

csv_vs_npz (original path): `{"rows_equal": true, "sha_equal": true, "n_rows_diff": null, "first_diff_idx": null, "max_price_diff": null, "max_ts_diff_us": null}`
price_stats (original path): `{"min": 118.2, "max": 124.95, "mean": 121.28800510383667, "qty_total": 14843841}`
F5 condition tallies (original path): `{'mst_up_30min': 0, 'bst_up': 20112, 'touch': 7724, 'reclaim': 20112, 'all_four': 0}`
npz content sha (original path): `ea6149039541c9ed3a205f8c57b434714989f2b0147318c654d58f1a7b95758d`
npz content sha (v7 path): `ea6149039541c9ed3a205f8c57b434714989f2b0147318c654d58f1a7b95758d`

Indicator samples (original path, 12:00/15:00/18:00 MSK + first signal):
- {"kind": "first_signal", "minute_msk": 1173, "mst_dir": 1, "mst_line": 120.21573331237016, "bst_dir": 1, "bst_line": 120.27102415088116, "macd": 0.07340791534966229, "macd_signal": 0.03030604429061527}