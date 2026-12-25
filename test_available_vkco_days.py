"""Preliminary daily VKCO research on available full-named tick files only.
Each day is independent; no cross-day warmup. Not a complete two-month test.
"""
import csv
import json
from pathlib import Path
from run_early_be import run_case

ROOT=Path(__file__).resolve().parent
OUT=ROOT/"reports"/"available_days"
def main():
    from vkco_engine import load_ticks
    OUT.mkdir(parents=True,exist_ok=True)
    rows=[]
    for path in sorted((ROOT/"data/ticks_tbank").glob("VKCO_ticks_2026-*.csv")):
        day=path.stem.removeprefix("VKCO_ticks_")
        if len(day)!=10 or not ("2026-10-24"<=day<="2026-12-23"):
            continue
        dest=OUT/(day+".json")
        if dest.exists():
            row=json.loads(dest.read_text(encoding="utf-8"))["metrics"]
        else:
            print("Testing",day,flush=True)
            ticks=load_ticks([path])
            if not ticks:
                print("Empty",day,flush=True)
                continue
            row,trades=run_case(ticks,(10,3.0,30,4.0),0.0025)
            row={"date":day,**row}
            tmp=dest.with_suffix(".tmp")
            tmp.write_text(json.dumps({"metrics":row,"trades":trades},ensure_ascii=False,indent=2),encoding="utf-8")
            tmp.replace(dest)
        rows.append(row)
        print(day,"trades",row["trades"],"net",row["net_pnl"],flush=True)
        with (OUT/"daily.csv").open("w",encoding="utf-8-sig",newline="") as f:
            w=csv.DictWriter(f,fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    print("Days:",len(rows),"Net per share:",round(sum(r["net_pnl"] for r in rows),6),flush=True)
    print("Preliminary only: independent days, missing/partial days excluded.",flush=True)
    print("Report:",OUT,flush=True)
if __name__=="__main__":
    main()
