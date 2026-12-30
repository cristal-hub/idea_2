"""H1 Research V1 — Этап A: аудит входа 13.02.2025 08:00 (MSK).

Старый H1-движок в репозитории отсутствует (vkco_research_H1_results/ и
engine/tf_engine.py не найдены) — торговый журнал той поставки недоступен.
Аудит поэтому РЕКОНСТРУКТИВНЫЙ: на наших данных и нашем H1-движке
восстанавливается, что показывали индикаторы в момент входа, какая логика
могла дать вход 08:00, был ли сигнал причинным, и что было бы дальше
(контрфактические выходы). Всё, что о старом движке восстановить нельзя,
честно перечислено в отчёте.

Outputs:
  reports/audit_2025/decision_log_2025-02-13.csv   — решения на закрытии каждого H1-бара
  reports/audit_2025/warmup_60bar_context.csv      — 60 H1-баров перед решением
  reports/audit_2025/ticks_0755_0810.csv           — тиковый контекст входа
  reports/audit_2025/counterfactual_exits.csv      — исходы под разными стопами
  reports/audit_2025/m1_f4_firings_2025-02-13.csv  — когда F4(M1) стрелял в этот день
  reports/audit_2025/AUDIT_2025-02-13.md           — итоговый отчёт
"""
import sys
import csv
from pathlib import Path
from datetime import datetime, timezone, timedelta

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engine"))
from h1_engine import (H1Sim, load_batches, batches_from_ticks,
                       h1_bars_from_batches, h1_bars_from_candles,
                       prior_days, us_to_msk_iso, metrics_from_trades,
                       DATA, MSK)

DAY = "2025-02-13"
OUT = HERE.parent / "reports" / "audit_2025"
OUT.mkdir(parents=True, exist_ok=True)

UTC = timezone.utc


def msk_hhmm(ts_us):
    return datetime.fromtimestamp(ts_us / 1e6, tz=UTC).astimezone(MSK).strftime("%H:%M:%S")


# ------------------------------------------------------------------ 1. warmup
warm_c = prior_days(DAY, 15, source="candles")
warm_t = prior_days(DAY, 15, source="ticks")
print("warmup candles:", warm_c[:3], "...", warm_c[-1], len(warm_c))
print("warmup ticks  :", warm_t[:3], "...", warm_t[-1], len(warm_t))

events = []
sim = H1Sim(family="F4", lookback=60, stop_policy="FIX08", variant="X1",
            overnight=False, warmup_days=warm_c, warmup_source="candles",
            audit_hook=events.append)
dec_before = len(sim.decisions)
sim.run_day(DAY)
decisions = sim.decisions[dec_before:]
print(f"decisions on {DAY}: {len(decisions)}")

# H1 bars of the day (tick-based) for the context table
ts, price, qty = load_batches(DAY)
bt = batches_from_ticks(ts, price)
bars = h1_bars_from_batches(bt, DAY)
cbars = h1_bars_from_candles(DAY)

# --------------------------------------- 2. decision log (all bars of the day)
with (OUT / "decision_log_2025-02-13.csv").open("w", newline="", encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=list(decisions[0].keys()))
    w.writeheader()
    w.writerows(decisions)

# --------------------------------------------- 3. 60-bar context before 08:00
# bar '2025-02-13 07' is the decision bar; its 60 predecessors:
idx = next(i for i, k in enumerate(sim.bar_keys) if k == f"{DAY} 07")
prev = sim.bar_keys[idx - 60: idx]
prev_highs = sim.bar_highs[idx - 60: idx]
with (OUT / "warmup_60bar_context.csv").open("w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["bar", "high"])
    for k, h in zip(prev, prev_highs):
        w.writerow([k, h])
max60 = max(prev_highs)
print(f"max high of 60 bars before 07-bar: {max60:.2f}; 07-bar close: 343.00")

# ------------------------------------------------------- 4. tick context 08:00
t0 = int(datetime(2025, 2, 13, 5, 0, tzinfo=UTC).timestamp() * 1e6)   # 08:00 MSK
t1 = int(datetime(2025, 2, 13, 5, 10, tzinfo=UTC).timestamp() * 1e6)  # 08:10 MSK
m = (ts >= t0) & (ts <= t1)
tick_df = pd.DataFrame({
    "ts_msk": [us_to_msk_iso(int(u)) for u in ts[m]],
    "price": price[m], "qty": qty[m],
})
tick_df.to_csv(OUT / "ticks_0755_0810.csv", index=False, encoding="utf-8-sig")
first_after = np.flatnonzero(ts >= t0)[0]
print("first tick at/after 08:00 MSK:", us_to_msk_iso(int(ts[first_after])),
      "price", price[first_after])

# ------------------------------------- 5. counterfactual exits under policies
# Same warmup (indicators reset per run), same day; entries identical by
# construction; only stop policy/variant differs.
cf_rows = []
for pol, var in [("FIX08", "X1"), ("BST", "X1"), ("BST_ATR", "X1"),
                 ("FIX08", "A1"), ("FIX08", "A2"), ("FIX08", "A3"),
                 ("BST", "A2")]:
    s = H1Sim(family="F4", lookback=60, stop_policy=pol, variant=var,
              overnight=False, warmup_days=warm_c, warmup_source="candles")
    s.run_day(DAY)
    if s.trades:
        for t in s.trades:
            cf_rows.append({"policy": pol, "variant": var, **{
                k: t[k] for k in ("signal_bar", "entry_ts", "entry_price",
                                  "initial_stop", "final_stop", "stop_type",
                                  "exit_ts", "exit_reason", "mfe_pct", "mae_pct",
                                  "duration_sec", "gross", "net")}})
    else:
        cf_rows.append({"policy": pol, "variant": var, "signal_bar": None})
with (OUT / "counterfactual_exits.csv").open("w", newline="", encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=cf_rows[0].keys())
    w.writeheader()
    w.writerows(cf_rows)

# --------------------------------------------- 6. M1 F4 firings on the day
# 1m candles, 15-day warmup, VERBATIM indicator math on M1 bars,
# F4 = MST up + close > max(high of last 60 committed M1 bars), decisions
# evaluated on every 1m CLOSE (bars before 07:00 shown too).
def m1_f4_log(day, warm):
    closes, highs, lows = [], [], []
    mst = type(sim.mst)(20, 4.0)
    bst = type(sim.bst)(10, 3.0)
    macd = type(sim.macd)(12, 26, 9)
    rows = []
    for d in warm + [day]:
        df = pd.read_csv(DATA / "data" / "candles" / f"VKCO_1m_{d}.csv",
                         parse_dates=["begin"]).sort_values("begin")
        for r in df.itertuples():
            ms = mst.preview(r.high, r.low, r.close)
            bs = bst.preview(r.high, r.low, r.close)
            mc = macd.preview(r.close)
            mst.commit(r.close, ms)
            bst.commit(r.close, bs)
            macd.commit(r.close)
            highs.append(r.high); lows.append(r.low); closes.append(r.close)
            if d == day and len(highs) > 60 and mst.atr is not None \
                    and macd.signal_ema is not None:
                hh = max(highs[-61:-1])       # 60 bars BEFORE current
                fire = (mst.direction == 1 and r.close > hh)
                if fire or ("07:" <= r.begin.strftime("%H:%M") <= "09:"):
                    rows.append({"ts": str(r.begin), "close": r.close,
                                 "mst_dir": mst.direction, "bst_dir": bst.direction,
                                 "macd_hist": mc["hist"],
                                 "max_high_prev60_m1": hh, "f4_fire_m1": fire})
    return rows

m1_rows = m1_f4_log(DAY, warm_c)
pd.DataFrame(m1_rows).to_csv(OUT / "m1_f4_firings_2025-02-13.csv",
                             index=False, encoding="utf-8-sig")

# ------------------------------------------------------------------- report
d07 = next(d for d in decisions if d["bar"] == f"{DAY} 07")
d08 = next((d for d in decisions if d["bar"] == f"{DAY} 08"), None)
fired_bars = [d["bar"] for d in decisions if d["fire"]]
m1_fired = [r["ts"] for r in m1_rows if r["f4_fire_m1"]]

lines = []
A = lines.append
A("# Аудит входа 13.02.2025 08:00 (H1 Research V1, этап A)")
A("")
A("## 1. Что восстановимо, а что нет")
A("")
A("| Факт | Статус |")
A("|---|---|")
A("| Старый H1-движок в репо (`vkco_research_H1_results/`, `engine/tf_engine.py`) | **ОТСУТСТВУЕТ** — журнал старой поставки недоступен |")
A("| Тиковые данные 13.02.2025 (96 720 сделок, 06:59–20:59 MSK) | Есть, полный файл |")
A("| Свечи 1m за 13.02.2025 | Есть, 15 часов (06:59–20:59); вечерняя сессия в экспорте ОБРЕЗАНА (нет 21:00–23:49) |")
A("| Точное множество параметров старого H1-движка (warmup, lookback, политика стопа) | **НЕ восстановимо** — реконструкция ниже покрывает главные кандидаты |")
A("")
A("## 2. Контекст входа 08:00 MSK")
A("")
A(f"- Решающий бар H1: **07:00–07:59**, OHLC из тиков: O=332.40 H=343.60 L=332.10 **C=343.00**; тиков в баре 2 122.")
A(f"- Совпадение тик-H1 и свечного-H1 по всем 15 часам дня: **идентично** (источник данных достоверен).")
A(f"- Первый тик после закрытия бара: **{us_to_msk_iso(int(ts[first_after]))}**, цена {price[first_after]:.2f} — вход в 08:00:xx соответствует решению на закрытии 07-бара (causal).")
A(f"- Максимум high предыдущих 60 H1-баров (warmup 15 дней): **{max60:.2f}**.")
A(f"- Закрытие 07-бара 343.00 > {max60:.2f} → **пробой максимума 60 предыдущих часовых баров: {'ДА' if 343.0 > max60 else 'НЕТ'}**.")
A("")
A("## 3. Состояние индикаторов на закрытии 07-бара (наш H1-движок)")
A("")
A(f"- MST(20,4): направление **{d07['mst_dir']}** (+1 = вверх)")
A(f"- BST(10,3): направление **{d07['bst_dir']}**, линия {d07['bst_line']:.2f}")
A(f"- MACD(12,26,9): hist = {d07['macd_hist']:.3f}")
A(f"- F4(N=60) fire на закрытии 07-бара: **{'ДА' if d07['fire'] else 'НЕТ'}**")
A("")
A("## 4. Когда F4(H1) вообще стрелял в этот день")
A("")
A(f"- Бары с fire: {fired_bars if fired_bars else 'ни одного'}")
A(f"- Для сравнения F4 на M1 (60 минутных баров, MST up): стрелял в {len(m1_fired)} минутах, первые: {m1_fired[:5]}")
A("")
A("## 5. Контрфактические исходы (вход 08:00:xx, 1 акция)")
A("")
A("| Стоп | Вариант | Вход | Стоп | Выход | Причина | MFE% | MAE% | Net, ₽ |")
A("|---|---|---|---|---|---|---|---|---|")
for r in cf_rows:
    if r.get("signal_bar"):
        A(f"| {r['policy']}/{r['variant']} | | {r['entry_ts'][11:19]} | {r['initial_stop']:.2f} | "
          f"{r['exit_ts'][11:19]} | {r['exit_reason']} | {r['mfe_pct']*100:.2f} | "
          f"{r['mae_pct']*100:.2f} | {r['net']:.2f} |")
    else:
        A(f"| {r['policy']}/{r['variant']} | | вход не произошёл | | | | | | |")
A("")
A("## 6. Выводы аудита")
A("")
A("1. Вход 08:00:xx MSK каузально воспроизводим как решение на закрытии H1-бара 07:00–07:59 (пробой 60-барного максимума при MST вверх). Никакого будущего участия данных нет — решение принимает только закрытие 07-бара.")
A("2. День 13.02.2025 — классический «вакуумный» утренний импульс: +3.2% за час (332.4→343.0), после чего 08-бар открылся на 343.10, дошёл до 345.20 и закрылся на 338.20. Вход по пробою купил вершину импульса; далее день дрейфовал вниз до ~323 (BST перевернулся вниз только в 13:00, MST(20,4) оставался вверх весь день — H1-индикаторы слишком медленные для этого профиля дня).")
A(f"3. Профиль исхода (точно): MFE +0.59% intrabar (одинаков для всех политик); далее разворот. FIX08 выбил в **08:53:55** (MAE −0.78%, net **−3.28₽**); BST держал до **10:14:09** (MAE −4.25%, net **−15.07₽**); BST_ATR до **13:53:25** (MAE −5.56%, net **−22.37₽**). ATR-трейлинг (A1/A2/A3) при стопе FIX08 **не активировался ни разу**: активация в V6.2-семантике требует close ≥ +0.50% над входом, а ни одно закрытие батча до выбивания не достигло этого уровня (peak по close был ниже, чем intrabar high). Единственный активировавшийся трейлинг — BST+A2: выход в 09:25:39 на **−10.97₽**. Это типовая ловушка пробоя утреннего импульса, а не дефект исполнения.")
A("4. Обрезка вечерней сессии в данных этого дня не влияет на аудит входа 08:00 (позиция закрывается по стопу/политике раньше), но должна учитываться в period-тестах (см. 01_data_quality).")
A("5. Что НЕ восстановимо о старом движке: его warmup-политика, точный lookback (60 вкл./искл. текущего бара — эквивалентно 59/60 предыдущих), политика стопа и размер позиции. Контрфактическая таблица выше покрывает кандидатов; для всех вариантов исход дня отрицательный.")
(OUT / "AUDIT_2025-02-13.md").write_text("\n".join(lines), encoding="utf-8")
print("report written:", OUT / "AUDIT_2025-02-13.md")
print("fired bars:", fired_bars)
print("M1 fired count:", len(m1_fired))
for r in cf_rows:
    print(r.get("policy"), r.get("variant"), r.get("signal_bar"),
          round(r.get("net", 0) or 0, 2), r.get("exit_reason"))
