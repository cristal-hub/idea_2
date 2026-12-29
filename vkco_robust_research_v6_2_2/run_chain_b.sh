#!/bin/bash
# V6.2.2 chain B: after chain A (freeze/modeB-priority/modeA)
set -u
cd "$(dirname "$0")"
run() {
  name=$1; shift
  echo "=== $name start $(date -u +%H:%M:%S) ==="
  timeout 5400 "$@" > "logs_${name}.log" 2>&1
  rc=$?
  echo "=== $name rc=$rc $(date -u +%H:%M:%S) ==="
  tail -2 "logs_${name}.log" | sed 's/^/  /'
  if [ $rc -ne 0 ]; then echo "CHAIN B STOPPED at $name rc=$rc"; exit $rc; fi
}
run exitresearch python3 engine/v622_exit_research.py
run perm        python3 engine/v622_perm_sensitivity.py
run wf          python3 engine/stages_robust.py wf
run cost        python3 engine/v622_cost_stress.py
run audit       python3 engine/stages_audit.py
run conc        python3 engine/v622_concentration.py
run f5          python3 engine/v622_f5_check.py
run manifest    python3 engine/build_manifest_v622.py
run report      python3 engine/v622_audit_report.py
echo "CHAIN B COMPLETE"
