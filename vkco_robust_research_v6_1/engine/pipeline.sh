#!/bin/bash
# V6.1 sequential compute pipeline (2 cores): ORIGINAL -> OTHER_ONLY ->
# STRESS_x1.5 -> STRESS_x2.0 -> FIX02..FIX05 (6 named configs) with
# checkpoint/resume per variant. Idempotent: finished tasks are skipped.
set -u
cd /home/z/my-project/repo
E=vkco_robust_research_v6_1/engine
R=vkco_robust_research_v6_1/results/compute
L=vkco_robust_research_v6_1/logs

run_variant () {  # variant [subset]
  V=$1; SUBSET=$2
  echo "=== $V queue ==="
  python3 $E/run_compute.py queue $V
  if [ -n "$SUBSET" ]; then
    # requeue with subset: rewrite tasks.json for the subset only
    python3 - $V "$SUBSET" <<'PYEOF'
import sys, json
sys.path.insert(0, 'vkco_robust_research_v6_1/engine')
from run_compute import task_list, CONFIG_SUBSET
import run_compute
v, sub = sys.argv[1], sys.argv[2].split(',')
run_compute.CONFIG_SUBSET = sub
tasks, seg = task_list(v, sub)
out = f'vkco_robust_research_v6_1/results/compute/{v}'
import os; os.makedirs(out, exist_ok=True)
json.dump({"tasks": [[c,d] for c,d in tasks],
           "seg_days": {d: sorted(list(x)) for d,x in seg.items()}},
          open(f'{out}/tasks.json','w'))
print(f"requeued {len(tasks)} subset tasks for {v}")
PYEOF
  fi
  echo "=== $V workers ==="
  python3 $E/run_compute.py worker $V 0 &
  P1=$!
  python3 $E/run_compute.py worker $V 1 &
  P2=$!
  wait $P1 $P2
  echo "=== $V aggregate ==="
  python3 $E/run_compute.py aggregate $V
}

run_variant ORIGINAL ""
run_variant OTHER_ONLY ""
run_variant STRESS_x1.5 ""
run_variant STRESS_x2.0 ""

# diagnostics: 6 named configs only
DIAG="F4_n60_x1,F5_a_x1,F4_n20_x1,F7_ema_x1,F3_a_x1,V3_baseline_imit_x1"
run_variant FIX02_ONLY "$DIAG"
run_variant FIX03_ONLY "$DIAG"
run_variant FIX04_ONLY "$DIAG"
run_variant FIX05_ONLY "$DIAG"

echo "=== PIPELINE COMPLETE ==="
