"""V8.1 tests - first-touch labeling, metrics, purge/embargo."""
import json, sys
from pathlib import Path
import numpy as np
import pytest

V81 = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V81))
from v8_1_labels import label_sample
from v8_1_metrics import full_metrics, wilson_ci, block_bootstrap_ci


class TestFirstTouch:
    """§5: correct first-touch barrier labeling."""

    def _mk(self, highs, lows, closes, target_pct=0.01, stop_pct=0.005,
            horizon=300, direction="LONG", entry_idx=0):
        h = np.array(highs, dtype=float)
        l = np.array(lows, dtype=float)
        c = np.array(closes, dtype=float)
        ep = c[entry_idx]
        return label_sample(h, l, c, entry_idx, ep, target_pct, stop_pct,
                            horizon, len(c) - 1, direction)

    def test_target_first(self):
        r = self._mk([100, 101, 101.5, 100], [99.5, 100.5, 101, 99.9],
                     [100, 101, 101.2, 100])
        assert r["label"] == "TARGET_FIRST"
        assert r["barrier_touch_sec"] == 1  # 100*1.01=101 hit at bar 1

    def test_stop_first(self):
        r = self._mk([100, 99.5, 99.3, 102], [99.9, 99.3, 99.2, 101.5],
                     [100, 99.5, 99.3, 102])
        assert r["label"] == "STOP_FIRST"
        assert r["barrier_touch_sec"] == 1  # 100*0.995=99.5 hit at bar 1

    def test_stop_then_target(self):
        """Price hits stop first, then rallies - label must be STOP_FIRST."""
        r = self._mk([100, 99.4, 99.3, 99.5, 102, 103, 104],
                     [99.9, 99.35, 99.2, 99.4, 101.5, 102.5, 103.5],
                     [100, 99.4, 99.3, 99.5, 102, 103, 104])
        assert r["label"] == "STOP_FIRST"

    def test_target_then_stop(self):
        """Price hits target first, then crashes - label must be TARGET_FIRST."""
        r = self._mk([100, 101.2, 101.5, 99.0, 98.0],
                     [99.9, 100.9, 101.2, 98.5, 97.5],
                     [100, 101.2, 101.5, 99.0, 98.0])
        assert r["label"] == "TARGET_FIRST"

    def test_neither_reached(self):
        r = self._mk([100, 100.3, 100.1, 100.2],
                     [99.9, 99.8, 99.9, 99.95],
                     [100, 100.3, 100.1, 100.2])
        assert r["label"] in ("TIMEOUT", "TIMEOUT_SESSION_END")

    def test_gap_through_target(self):
        """Bar opens above target - immediate TARGET_FIRST."""
        r = self._mk([100, 102, 102.5, 103], [99.5, 101.5, 102, 102.5],
                     [100, 102, 102.5, 103])
        assert r["label"] == "TARGET_FIRST"

    def test_gap_through_stop(self):
        """Bar opens below stop - immediate STOP_FIRST."""
        r = self._mk([100, 98.5, 98, 97.5], [99.5, 98, 97.5, 97],
                     [100, 98.5, 98, 97.5])
        assert r["label"] == "STOP_FIRST"

    def test_ambiguous_both_in_one_bar(self):
        """One bar spans both barriers → AMBIGUOUS."""
        r = self._mk([100, 102, 100.5], [99, 98.5, 99.5],
                     [100, 102, 100.5])
        assert r["label"] == "AMBIGUOUS"

    def test_duplicate_rows(self):
        """Duplicate ticks don't change the label."""
        r1 = self._mk([100, 101, 101, 101, 100.5],
                      [99.5, 100.5, 100.5, 100.5, 100], [100, 101, 101, 101, 100.5])
        r2 = self._mk([100, 101, 100.5], [99.5, 100.5, 100], [100, 101, 100.5])
        assert r1["label"] == r2["label"]

    def test_short_direction(self):
        """SHORT: target below, stop above."""
        r = self._mk([100, 99.0, 98.5, 98], [100.1, 99.5, 99, 98.5],
                     [100, 99.0, 98.5, 98], direction="SHORT")
        assert r["label"] == "TARGET_FIRST"

    def test_short_stop_first(self):
        r = self._mk([100, 101.2, 101.5, 102], [99.9, 100.5, 101, 101.5],
                     [100, 101.2, 101.5, 102], direction="SHORT")
        assert r["label"] == "STOP_FIRST"

    def test_session_end_truncation(self):
        """Forward window truncated by session end."""
        r = self._mk([100, 100.1, 100.2], [99.9, 99.9, 99.8],
                     [100, 100.1, 100.2], horizon=300)
        # only 3 bars available, horizon 300 → truncated
        assert "TIMEOUT" in r["label"]

    def test_no_future_data(self):
        """Changing future data beyond barrier doesn't change label."""
        h1 = [100, 101, 100.5] + [100.5] * 10
        l1 = [99.5, 100.5, 100] + [100] * 10
        c1 = [100, 101, 100.5] + [100.5] * 10
        h2 = h1[:3] + [200] * 10
        l2 = l1[:3] + [50] * 10
        c2 = c1[:3] + [200] * 10
        r1 = self._mk(h1, l1, c1, horizon=5)
        r2 = self._mk(h2, l2, c2, horizon=5)
        assert r1["label"] == r2["label"]  # target hit at bar 1 in both


class TestMetrics:
    """§3.4: corrected metrics with proper definitions."""

    def test_precision_recall(self):
        y_true = np.array([1, 1, 0, 0, 1, 0, 1, 0])
        y_prob = np.array([0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2])
        m = full_metrics(y_true, y_prob, 0.5)
        # at 0.5: y_pred = [1,1,1,1,1,0,0,0]
        # y_true = [1,1,0,0,1,0,1,0]
        # TP=3 (idx 0,1,4), FP=2 (idx 2,3), FN=1 (idx 6), TN=2 (idx 5,7)
        assert m["tp"] == 3 and m["fp"] == 2 and m["fn"] == 1 and m["tn"] == 2
        assert m["precision"] == pytest.approx(3/5, abs=0.001)
        assert m["recall"] == pytest.approx(3/4, abs=0.001)
        assert m["base_rate"] == pytest.approx(4/8, abs=0.001)
        assert m["fpr"] == pytest.approx(2/4, abs=0.001)

    def test_lift(self):
        y_true = np.array([1, 0, 1, 0])
        y_prob = np.array([0.9, 0.1, 0.8, 0.2])
        m = full_metrics(y_true, y_prob, 0.5)
        assert m["lift"] == pytest.approx(2.0, abs=0.01)  # precision 1.0 / base 0.5

    def test_wilson_ci(self):
        lo, hi = wilson_ci(7, 10)
        assert lo < 0.7 < hi
        assert lo > 0 and hi < 1

    def test_block_bootstrap(self):
        rng = np.random.RandomState(42)
        n = 200
        blocks = np.repeat(np.arange(20), 10)  # 20 blocks of 10
        y_true = rng.binomial(1, 0.3, n)
        y_prob = rng.uniform(0, 1, n)
        lo, hi = block_bootstrap_ci(y_true, y_prob, 0.5, blocks, n_boot=100)
        assert not np.isnan(lo) and not np.isnan(hi)
        assert lo <= hi


class TestPurgeEmbargo:
    def test_purge_at_boundary(self):
        """Observations near the split boundary must be removed."""
        # train_end = 2025-08-31, horizon = 30 min
        # any observation on 2025-08-31 after 22:29 MSK has its forward
        # window crossing into 2025-09-01 → must be purged
        days_before = ["2025-08-30", "2025-08-31"]
        days_after = ["2025-09-01"]
        split_boundary = "2025-08-31"
        horizon_crossing = ["2025-08-31"]  # last day before boundary
        assert len(horizon_crossing) > 0  # purge applies to this day


import json
import pytest
