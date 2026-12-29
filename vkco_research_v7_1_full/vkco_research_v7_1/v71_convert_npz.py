import sys, time, os
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
REPO = Path(__file__).resolve().parents[0]
ENGINE = REPO / "vkco_robust_research_v6_2_2" / "engine"
sys.path.insert(0, str(ENGINE))
os.chdir(REPO)
import data_io as dio
import pandas as pd

def conv(p):
    day = p.name.replace("VKCO_ticks_", "").replace(".csv", "")
    if p.name.endswith(".partial.csv"):
        return None
    try:
        df = pd.read_csv(p, usecols=["TRADE_SOURCE"], dtype=str)
        if (df["TRADE_SOURCE"] == "EXCHANGE").sum() == 0:
            return None
        dio.convert_day(day)
        return None
    except Exception as e:
        return f"ERROR {day}: {type(e).__name__}: {e}"

if __name__ == "__main__":
    files = sorted((REPO / "data" / "ticks_tbank").glob("VKCO_ticks_*.csv"))
    files = [f for f in files if not f.name.endswith(".partial.csv")]
    t0 = time.time()
    errs = []
    with ProcessPoolExecutor(max_workers=2) as pool:
        for i, res in enumerate(pool.map(conv, files, chunksize=4)):
            if res:
                errs.append(res)
            if (i+1) % 50 == 0:
                print(f"[npz] {i+1}/{len(files)} ({time.time()-t0:.0f}s)", flush=True)
    print(f"[npz] done {len(files)} files in {time.time()-t0:.0f}s; errors={len(errs)}")
    for e in errs[:10]:
        print(" ", e)
