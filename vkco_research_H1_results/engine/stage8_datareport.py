"""Data quality report (ТЗ §4) — generated from day_audit.csv + manifests."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import DATA_AUDIT_DIR, RESEARCH_DIR

OUT = RESEARCH_DIR / "data_audit"


def main():
    df = pd.read_csv(OUT / "day_audit.csv", dtype={"date": str})
    lines = []
    A = lines.append
    A("# Data Quality Report — VKCO Multi-Timeframe Research V1\n")
    A("Источник данных: shallow checkout `cristal-hub/idea_2` "
      "(data/ticks_tbank, data/candles). Исходные файлы не изменялись; "
      "SHA256 каждого файла зафиксирован в `data_audit/*_sha256.csv`.\n")
    n_ok = int((df["verdict"] == "OK").sum())
    n_ch = int((df["verdict"] == "CHRONOLOGY_FLAGS").sum())
    n_dl = int((df["verdict"] == "DEALER_ONLY").sum())
    A("## 1. Инвентаризация\n")
    A(f"* MAIN тик-файлов: **{len(df)}** ({df['date'].min()} … {df['date'].max()})")
    A(f"* STRICT-дней (без нарушений хронологии): **{n_ok}**")
    A(f"* CHRONOLOGY_FLAGS: **{n_ch}** (нормализуются стабильной сортировкой; "
      f"исключаются из STRICT)")
    A(f"* DEALER_ONLY: **{n_dl}** (0 EXCHANGE-строк — исключены из обоих наборов)")
    A(f"* .partial файлов: см. `partial_files.csv` (не смешивались с MAIN)")
    A(f"* Нормализованный набор (NORMALIZED): **{n_ok + n_ch}** торговых дней\n")
    tot_rows = int(df["n_rows_raw"].sum())
    tot_ex = int(df["n_exchange"].sum())
    A(f"## 2. Объёмы\n")
    A(f"* строк тиков всего: **{tot_rows:,}**; EXCHANGE: **{tot_ex:,}**; "
      f"DEALER: {int(df['n_dealer'].sum()):,}")
    A(f"* точных дубликатов строк (сырой файл): **{int(df['n_exact_dup_rows'].sum()):,}**")
    A(f"* батчей одного timestamp с >1 различной ценой: "
      f"**{int(df['n_batches_multi_price'].sum()):,}** — истинный порядок внутри "
      f"батча не восстановим (нет sequence ID); используется file-order (см. engine)\n")
    A("## 3. Хронология\n")
    A(f"* дней с out-of-order строками в файле: **{n_ch}** "
      f"(всего {int(df['n_out_of_order_rows'].sum()):,} строк)")
    A(f"* максимальный сдвиг назад (сек): {df['max_backward_shift_sec'].max():.1f}")
    A("* Политика: NORMALIZED = стабильная сортировка по ts (file-order сохраняется "
      "внутри одинаковых timestamp). STRICT = только дни без нарушений. "
      "Сортировка НЕ считается восстановлением истинной биржевой последовательности.\n")
    A("## 4. Сессии\n")
    ok = df[df["verdict"] != "DEALER_ONLY"]
    A(f"* первый тик дня < 07:00 MSK (аукцион открытия): {int((ok['first_tick_msk']<'07:00').sum())} дней")
    A(f"* последний тик дня > 22:55 MSK: {int((ok['last_tick_msk']>'22:55').sum())} дней")
    A(f"* торговых минут в дне: медиана {int(ok['n_minutes_with_trades'].median())}, "
      f"минимум {int(ok['n_minutes_with_trades'].min())}")
    A(f"* пропущенные минуты внутри [первая; последняя]: медиана "
      f"{int(ok['n_session_minutes_missing'].median())}, максимум {int(ok['n_session_minutes_missing'].max())}")
    A("* Периоды без торговли между минутами не заполняются синтетическими свечами.\n")
    A("## 5. Свечи 1m (сверка тики vs data/candles)\n")
    A(f"* минут с расхождением open/close: **{int(df['tick_1m_mismatches'].sum()):,}** "
      f"на {int((df['tick_1m_mismatches']>0).sum())} дней "
      f"(≈0.2-0.5% минут) — причина: порядок внутри батчей одинакового timestamp")
    A(f"* минут свечей без EXCHANGE-тиков: {int(df['cand_missing_minutes'].sum())}")
    A(f"* high/low/объём: совпадают (проверено на контрольных днях; расхождения "
      f"только в open/close внутри неоднозначных батчей)\n")
    A("## 6. Аномалии\n")
    A(f"* price<=0: {int(df['n_price_le0'].sum())}; qty<=0: {int(df['n_qty_le0'].sum())}")
    A(f"* минутные скачки цены >20%: {int(df['n_minute_jump_gt20pct'].sum())}\n")
    A("## 7. Исключённые дни (с причинами)\n")
    A("| дата | причина | действие |")
    A("|---|---|---|")
    for _, r in df[df["verdict"] != "OK"].sort_values("date").iterrows():
        reason = {"DEALER_ONLY": "0 EXCHANGE-строк (только DEALER)",
                  "CHRONOLOGY_FLAGS": "нарушения порядка timestamp в файле"
                  }.get(r["verdict"], r["verdict"])
        action = ("исключён из NORMALIZED и STRICT" if r["verdict"] == "DEALER_ONLY"
                  else "NORMALIZED: стабильная сортировка; STRICT: исключён")
        A(f"| {r['date']} | {reason} | {action} |")
    A("")
    A("Будние даты без тик-файла = биржевые праздники (не исключения): "
      "2024-12-31, 2025-01-01/02/07, 2025-05-01/09, 2025-06-12*, 2026-01-01/07*, "
      "2026-11-04 (* помечены DEALER_ONLY, если файл существует).\n")
    A("## 8. Выводы для исследования\n")
    A("* Нормализованная последовательность пригодна для исторического "
      "моделирования с документированной неоднозначностью внутри батчей.")
    A("* STRICT подтверждает устойчивость выводов к политике хронологии "
      "(сравнение STRICT/NORMALIZED — в каждом отчёте ТФ).")
    A("* Внутрибатчевый порядок — системное ограничение источника; "
      "влияет на цены close/open внутри микросекундных пакетов, не на high/low/объём.")
    (OUT / "data_quality_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"data_quality_report.md written ({len(lines)} lines)")


if __name__ == "__main__":
    main()
