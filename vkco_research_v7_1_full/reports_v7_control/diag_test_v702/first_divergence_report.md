# first_divergence_report — day 2026-08-25

- engine dir: `/home/z/projects/draft-619c999c-3a54-47af-bdda-65c71526461e/idea_2_v71/vkco_robust_research_v6_2_2/engine`
- indicator source: ref=`v61_engine` v7=`v61_engine`
- reference path sim: `/home/z/projects/draft-619c999c-3a54-47af-bdda-65c71526461e/idea_2_v71/vkco_robust_research_v6_2_2/engine/sim.py`
- v7 path sim: `/home/z/projects/draft-619c999c-3a54-47af-bdda-65c71526461e/idea_2_v71/vkco_robust_research_v6_2_2/engine/sim.py`
- **FIRST DIVERGENCE: none** (`None`)
- ENGINE MATCH: **MATCH**
- DATA MATCH: **REFERENCE DATA UNAVAILABLE**
- REFERENCE REPRODUCTION: **MATCH** {'control_trades': 3, 'this_machine_trades': 3, 'diffs': []}
- FULL VALIDATION: **PARTIAL — see levels above**
  - reference V6.2.2: `None`
  - actual V7: `None`

| Stage | original V6.2.2 path | V7 path | match |
|---|---:|---:|---|
| csv_rows | 56820 | 56820 | OK |
| npz_rows | 56820 | 56820 | OK |
| batches | 29097 | 29097 | OK |
| ticks | 56820 | 56820 | OK |
| candle_rows_warmup_total | 10047 | 10047 | OK |
| warmup_days_count | 10 | 10 | OK |
| mst_up_flips | 10 | 10 | OK |
| bst_up_flips | 14 | 14 | OK |
| macd_crosses | 384 | 384 | OK |
| signal_count | 3 | 3 | OK |
| trade_count | 3 | 3 | OK |
| opened | 3 | 3 | OK |
| closed | 3 | 3 | OK |

csv_vs_npz (original path): `{"rows_equal": true, "sha_equal": true, "n_rows_diff": null, "first_diff_idx": null, "max_price_diff": null, "max_ts_diff_us": null}`
price_stats (original path): `{"min": 118.2, "max": 124.95, "mean": 121.28800510383668, "qty_total": 14843841}`
F5 condition tallies (original path): `{'mst_up_30min': 8393, 'bst_up': 17118, 'touch': 11408, 'reclaim': 17118, 'all_four': 4}`
npz content sha (original path): `0e9819da107a839fd5de3c277ae6e25adf627636338974e40b5e65c96a33566a`
npz content sha (v7 path): `0e9819da107a839fd5de3c277ae6e25adf627636338974e40b5e65c96a33566a`

Indicator samples (original path, 12:00/15:00/18:00 MSK + first signal):
- {"kind": "first_signal", "minute_msk": 419, "mst_dir": 1, "mst_line": 120.21573331237016, "bst_dir": 1, "bst_line": 120.27102415088116, "macd": 0.07340791534966229, "macd_signal": 0.03030604429061527}
- {"kind": "checkpoint_12:00", "minute_msk": 720, "mst_dir": 1, "mst_line": 118.88024626609786, "bst_dir": 1, "bst_line": 119.07591386398468, "macd": 0.171076291192378, "macd_signal": 0.04901618274602789}
- {"kind": "checkpoint_15:00", "minute_msk": 900, "mst_dir": -1, "mst_line": 120.23918466246681, "bst_dir": -1, "bst_line": 120.06645258083405, "macd": -0.001692131432463384, "macd_signal": -0.020699725405970135}
- {"kind": "checkpoint_18:00", "minute_msk": 1080, "mst_dir": 1, "mst_line": 122.91092314968394, "bst_dir": 1, "bst_line": 123.14851778224346, "macd": 0.24472704094729636, "macd_signal": 0.2759645309598787}

Trades (original path):
- 2026-08-25T07:23:45.311093+00:00 -> 2026-08-25T08:08:29.660508+00:00 @ 121.7743->120.7259 FIXED_SL_X1 net=-1.16975
- 2026-08-25T09:38:03.721675+00:00 -> 2026-08-25T09:43:31.863310+00:00 @ 119.4239->118.4263 FIXED_SL_X1 net=-1.1165
- 2026-08-25T13:07:42.040440+00:00 -> 2026-08-25T17:01:14.170513+00:00 @ 121.1242->120.076 FIXED_SL_X1 net=-1.16884