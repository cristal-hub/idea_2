# first_divergence_report — day 2026-09-15

- engine dir: `/home/z/projects/draft-619c999c-3a54-47af-bdda-65c71526461e/idea_2/vkco_robust_research_v6_2_2/engine`
- reference path sim: `/home/z/projects/draft-619c999c-3a54-47af-bdda-65c71526461e/idea_2/vkco_robust_research_v6_2_2/engine/sim.py`
- v7 path sim: `/home/z/projects/draft-619c999c-3a54-47af-bdda-65c71526461e/idea_2/vkco_robust_research_v6_2_2/engine/sim.py`
- **FIRST DIVERGENCE: none** (`None`)
  - reference V6.2.2: `None`
  - actual V7: `None`

| Stage | original V6.2.2 path | V7 path | match |
|---|---:|---:|---|
| csv_rows | 22173 | 22173 | OK |
| npz_rows | 22173 | 22173 | OK |
| batches | 12786 | 12786 | OK |
| ticks | 22173 | 22173 | OK |
| candle_rows_warmup_total | 9952 | 9952 | OK |
| warmup_days_count | 10 | 10 | OK |
| mst_up_flips | 22 | None | **DIFF** |
| bst_up_flips | 27 | None | **DIFF** |
| macd_crosses | 554 | None | **DIFF** |
| signal_count | 1 | 1 | OK |
| trade_count | 1 | 1 | OK |

F5 condition tallies (original path): `{'mst_up_30min': 2529, 'bst_up': 8097, 'touch': 13778, 'reclaim': 8097, 'all_four': 2}`
npz content sha (original path): `af20eafe337d6f0e8e16a42cecbac34702f72410dc4ea91fc4d7808ab5ce9d4d`
npz content sha (v7 path): `af20eafe337d6f0e8e16a42cecbac34702f72410dc4ea91fc4d7808ab5ce9d4d`

Trades (original path):
- 2026-09-15T05:06:02.922742+00:00 -> 2026-09-15T08:04:58.187760+00:00 @ 120.8242->119.826 FIXED_SL_X1 net=-1.11846