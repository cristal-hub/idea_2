#!/bin/bash
# V6.2.1 remaining pipeline after freeze/modeA/modeB:
# audit -> mfe -> wf -> cost -> sens -> conc -> regime -> charts
set -u
cd "$(dirname "$0")"
run() {
  name=$1; shift
  echo "=== $name start $(date -u +%H:%M:%S) ==="
  timeout 5400 "$@" > "logs_${name}.log" 2>&1
  rc=$?
  echo "=== $name rc=$rc $(date -u +%H:%M:%S) ==="
  tail -2 "logs_${name}.log" | sed 's/^/  /'
  if [ $rc -ne 0 ]; then echo "PIPELINE STOPPED at $name rc=$rc"; exit $rc; fi
}
run audit   python3 engine/stages_audit.py
run mfe     python3 engine/stages_analytics.py
run wf      python3 engine/stages_robust.py wf
run cost    python3 engine/stages_robust.py cost
run sens    python3 engine/stages_robust.py sens
run conc    python3 engine/stages_robust.py conc
run regime  python3 engine/stages_robust.py regime
run charts  python3 engine/stages_charts.py
echo "PIPELINE COMPLETE"
