"""VKCO Multi-Timeframe Research V1 — global configuration.

Historical simulation only. No live trading, no broker connection,
no integration with Samsung-V4-CORE (ТЗ §3).

Data root: shallow git checkout of cristal-hub/idea_2 (data never modified).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time as dtime
from pathlib import Path

# ---------------------------------------------------------------- paths
RESEARCH_DIR = Path(__file__).resolve().parents[1]
# repo checkout root (contains data/ticks_tbank).  Overridable via env.
REPO_ROOT = Path(os.environ.get("VKCO_REPO_ROOT", "/tmp/vkco/idea_2"))
TICKS_DIR = REPO_ROOT / "data" / "ticks_tbank"
CANDLES_DIR = REPO_ROOT / "data" / "candles"
DOWNLOAD_LOGS_DIR = REPO_ROOT / "data" / "download_logs"
NPZ_DIR = RESEARCH_DIR / "results" / "npz_cache"      # derived cache (not source data)
RESULTS_DIR = RESEARCH_DIR / "results"
DATA_AUDIT_DIR = RESEARCH_DIR / "data_audit"

# ---------------------------------------------------------------- session (MSK)
MSK_TZ_OFFSET_H = 3.0
SESSION_START = dtime(7, 0)      # documented from data: first EXCHANGE minutes ~06:59:5x auction
SESSION_END = dtime(22, 59)      # positions force-closed at/below this time (ТЗ §16)
PRICE_STEP = 0.05                # VKCO price grid (V6.1 parity)

# ---------------------------------------------------------------- costs (ТЗ §15)
COMMISSION_PER_SIDE = 0.0005     # 0.05% per side
SLIPPAGE_PER_SIDE = 0.0002       # 0.02% per side
COST_MULTIPLIERS = (1.0, 1.5, 2.0)

# ---------------------------------------------------------------- timeframes
TIMEFRAMES = ("M5", "M15", "M30", "H1")
TF_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60}

# ---------------------------------------------------------------- families (V6.1 frozen rules)
FAMILY_CONFIGS = {
    # F4 with BST initial stop, exit X1 (initial stop only)  — «F4 BST»
    "F4_BST":     {"family": "F4", "lookback": 60, "exit_kind": "X1", "stop_policy": "BST"},
    # F4 with BST_ATR initial stop, exit X1                   — «F4 BST_ATR»
    "F4_BST_ATR": {"family": "F4", "lookback": 60, "exit_kind": "X1", "stop_policy": "BST_ATR"},
    # F5 with FIX08 initial stop, exit X1                     — «F5 FIX08»
    "F5_FIX08":   {"family": "F5", "exit_kind": "X1", "stop_policy": "FIX08"},
    # F1 control (BST flip + MST + MACD), X0 protocol (BE+trail), stop BST
    "F1_X0":      {"family": "F1", "exit_kind": "X0", "stop_policy": "BST"},
}
COOLDOWN_SEC_DEFAULT = 60

# ---------------------------------------------------------------- data splits
# Chronological. PURGE/EMBARGO days are removed BETWEEN segments to prevent
# leak through overlapping episodes (ТЗ §17).
TRAIN_PERIOD      = ("2024-12-26", "2025-05-31")
VALIDATION_PERIOD = ("2025-06-06", "2025-12-31")   # 5 calendar days embargo after train
TEST_PERIOD       = ("2026-01-09", "2026-12-25")   # 8 calendar days embargo after validation
WALK_FORWARD_FOLDS = [
    # (train_start, train_end, val_end, test_end) — rolling, step by test window
    ("2024-12-26", "2025-06-30", "2025-09-30", "2025-12-31"),
    ("2024-12-26", "2025-09-30", "2025-12-31", "2026-03-31"),
    ("2024-12-26", "2025-12-31", "2026-03-31", "2026-06-30"),
    ("2024-12-26", "2026-03-31", "2026-06-30", "2026-09-30"),
    ("2024-12-26", "2026-06-30", "2026-09-30", "2026-12-25"),
]
WF_EMBARGO_DAYS = 3          # calendar days dropped between train/val and val/test
RANDOM_SEED_BASE = 42
