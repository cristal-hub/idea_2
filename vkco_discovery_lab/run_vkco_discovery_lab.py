# -*- coding: utf-8 -*-
"""VKCO Strategy Discovery Lab — единый запуск исследования.

Поиск эффективной внутридневной стратегии VKCO на исторических данных.
Только исследовательские виртуальные сделки: никаких реальных заявок,
подключений к брокеру и реальных денег. Существующий тестер V3 и движок
vkco_engine.py не изменяются (V3 вызывается как контроль через subprocess).

Запуск (Windows / PowerShell / Python 3.11):
    py -3.11 run_vkco_discovery_lab.py
Повторный запуск без перезагрузки данных — тики читаются из локального
кэша; завершённые этапы пропускаются по маркерам, принудительный перезапуск
с этапа N: --from-stage N.

Структура отчётов: reports/vkco_discovery_lab/
Итоговый архив: reports/vkco_discovery_lab.zip (без исходных тиков).
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import vkco_discovery_core as core
from vkco_discovery_core import (
    DayCache, StrategySpec, RunResult, compute_metrics, run_variants,
    split_periods, discover_days, data_coverage_rows, coverage_summary,
    stage_a_move_rows, stage_a_benchmark_rows, annotate_trades_with_moves,
    stage_b_rows, stage_c_specs, sequence_variant_specs, lab_v3_port_spec,
    stage_d_filter_specs, stage_e_specs, stage_g_specs, stage_h_specs,
    strategy_rows_for_csv, counterfactual_filter_rows, stage_e_rows,
    stage_f_delay_rows, move_confirmation_lags, signal_funnel_rows,
    blocked_candidate_rows, stage_g_rows, trailing_analysis_rows,
    walk_forward_rows, robustness_rows, select_best_spec,
    v3_control_metrics, run_v3_controls, write_csv, chart_trade_example,
    chart_equity, chart_monthly_net, chart_funnel, find_tick_file,
    SPLIT_IS, SPLIT_CV, SPLIT_FINAL,
)

OUT_DIR_NAME = "reports/vkco_discovery_lab"
STAGES = (
    "coverage",    # 1  данные и покрытие
    "moves",       # 2  этап A: движения и эталон
    "features",    # 3  этап B: признаки раннего входа
    "baseline",    # 4  этап C: базовые модели + контроль V3
    "filters",     # 5  этап D: фильтры по одному
    "breakouts",   # 6  этап E: защита от ложных пробоев
    "exits",       # 7  этап G: модели выхода
    "params",      # 8  этап H: ограниченный подбор параметров
    "final",       # 9  финальные кандидаты, устойчивость, walk-forward
    "reports",     # 10 графики, summary, ZIP
)


def _stdout_enc() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


class Lab:
    """Контекст запуска: пути, кэш, журнал ошибок, маркеры этапов."""

    def __init__(self, data_dir: Path, out_dir: Path, want_days: int,
                 run_v3: bool = True, make_charts: bool = True):
        self.data_dir = data_dir
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.charts_dir = out_dir / "charts"
        self.cache = DayCache(_HERE / ".discovery_cache")
        self.want_days = want_days
        self.run_v3_flag = run_v3
        self.make_charts = make_charts
        self.errors: List[str] = []
        self.t_start = time.time()
        self.t_start_fmt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.dates: List[str] = []
        self.periods: Dict[str, List[str]] = {}
        self.summary_facts: Dict = {}
        # результаты, передаваемые между этапами
        self.res_moves: Optional[RunResult] = None
        self.res_base: Optional[RunResult] = None
        self.best_entry_name: str = ""
        self.v3_res: Dict[str, Dict] = {}
        self.v3_trades_all: List[Dict] = []
        self.final_specs: List[StrategySpec] = []

    # -- служебное ---------------------------------------------------------

    def log(self, msg: str) -> None:
        print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg),
              flush=True)

    def error(self, msg: str) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.errors.append("[%s] %s" % (stamp, msg))
        print("ОШИБКА: %s" % msg, file=sys.stderr, flush=True)

    def marker(self, stage: str) -> Path:
        return self.out_dir / (".stage_%s.done" % stage)

    def done(self, stage: str) -> bool:
        return self.marker(stage).is_file()

    def finish(self, stage: str) -> None:
        self.marker(stage).write_text(
            datetime.now().isoformat(), encoding="utf-8")

    def write_errors_log(self) -> None:
        lines = list(self.errors)
        if not lines:
            lines.append("Ошибок не зафиксировано.")
        (self.out_dir / "errors.log").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def progress(self, msg: str) -> None:
        pass  # прогресс внутри run_variants печатается отдельно

    # -- подготовка --------------------------------------------------------

    def prepare(self) -> bool:
        self.log("VKCO Strategy Discovery Lab")
        self.log("Только исторические данные и виртуальные сделки.")
        self.dates = discover_days(self.data_dir, self.want_days)
        if not self.dates:
            self.error("не найдено валидированных торговых дней в data/")
            return False
        self.periods = split_periods(self.dates)
        self.log("Торговых дней: %d (%s .. %s)" % (
            len(self.dates), self.dates[0], self.dates[-1]))
        for ph in (SPLIT_IS, SPLIT_CV, SPLIT_FINAL):
            d = self.periods[ph]
            self.log("  %s: %d дней%s" % (
                ph, len(d), (" (%s..%s)" % (d[0], d[-1])) if d else ""))
        if len(self.dates) < 120:
            self.log("ВНИМАНИЕ: доступно %d дней вместо желаемых 120. "
                     "Токен Т-Инвестиций в окружении не найден, дозагрузка "
                     "невозможна; исследование выполнено на доступной "
                     "истории." % len(self.dates))
        return True

    # ------------------------------------------------------------------ 1
    def stage_coverage(self) -> None:
        self.log("Этап 1/10. Проверка данных и покрытия...")
        rows = data_coverage_rows(self.dates, self.data_dir, self.cache)
        write_csv(self.out_dir / "data_coverage.csv", rows)
        s = coverage_summary(self.dates, rows)
        self.summary_facts["coverage"] = s
        self.log("  дней %d, полных %d, свечей %d, тиков %d" % (
            s["n_days"], s["n_full_days"], s["total_candles"],
            s["total_ticks"]))
        bad = [r for r in rows if r.get("status") != "OK"]
        if bad:
            self.error("дни с ошибками чтения: %s" % ", ".join(
                r["date"] for r in bad))

    # ------------------------------------------------------------------ 2
    def stage_moves(self) -> None:
        self.log("Этап 2/10. Этап A: поиск сильных движений и эталон...")
        res = run_variants([], self.dates, self.data_dir, self.cache,
                           collect_moves=True, collect_events=True,
                           progress=self.progress)
        self.res_moves = res
        move_rows = stage_a_move_rows(res)
        bench_rows = stage_a_benchmark_rows(res, self.dates)
        # Единый файл: детальные движения + дневной эталон (row_type).
        for r in move_rows:
            r["row_type"] = "move"
        for r in bench_rows:
            r["row_type"] = "day_benchmark"
        write_csv(self.out_dir / "market_opportunities.csv",
                  move_rows + bench_rows)
        total_moves = sum(len(v) for v in res.moves_by_date.values())
        refs = [m["reference"] for ds in res.moves_by_date.values()
                for m in ds if m.get("reference")]
        ideal = sum(r["ideal_rub"] for r in refs)
        real = sum(r["net_rub"] for r in refs)
        part = [r["part_passed_at_entry"] for r in refs
                if r["part_passed_at_entry"] is not None]
        dur = [m["duration_min"] for ds in res.moves_by_date.values()
               for m in ds]
        self.summary_facts["moves"] = {
            "moves_total": total_moves,
            "moves_per_day": total_moves / max(len(self.dates), 1),
            "ideal_sum": ideal, "realistic_sum": real,
            "avg_part_passed": sum(part) / len(part) if part else None,
            "avg_duration": sum(dur) / len(dur) if dur else None,
        }
        self.log("  движений >=1%%: %d (%.1f/день); эталон: идеал %.2f "
                 "руб/акц, реалистично %.2f руб/акц" % (
                     total_moves, total_moves / max(len(self.dates), 1),
                     ideal, real))

    # ------------------------------------------------------------------ 3
    def stage_features(self) -> None:
        assert self.res_moves is not None
        self.log("Этап 3/10. Этап B: признаки раннего входа...")
        rows = stage_b_rows(self.res_moves.candidate_events)
        write_csv(self.out_dir / "entry_features.csv", rows)
        lag_rows, last_rows = move_confirmation_lags(self.res_moves)
        write_csv(self.out_dir / "confirmation_lags.csv", lag_rows)
        # узкое место последовательности БСТ+МСТ+MACD
        bott = {}
        for r in last_rows:
            bott[r["bottleneck"]] = bott.get(r["bottleneck"], 0) + 1
        self.summary_facts["bottleneck"] = bott
        self.summary_facts["lags"] = lag_rows
        self.log("  событий-кандидатов: %d; строк признаков: %d" % (
            len(self.res_moves.candidate_events), len(rows)))
        self.res_moves.day_rows = {}  # освободить память
        self.res_moves.candidate_events = []

    # ------------------------------------------------------------------ 4
    def stage_baseline(self) -> None:
        self.log("Этап 4/10. Этап C: базовые модели входа + контроль V3...")
        specs = stage_c_specs() + sequence_variant_specs()
        res = run_variants(specs, self.dates, self.data_dir, self.cache,
                           collect_moves=True, progress=self.progress)
        self.res_base = res
        annotate_trades_with_moves(res)
        lab_rows = strategy_rows_for_csv(res, specs, self.periods)
        # Контроль V3: точный существующий тестер.
        if self.run_v3_flag:
            try:
                self.v3_res = run_v3_controls(
                    {ph: self.periods[ph] for ph in
                     (SPLIT_IS, SPLIT_CV, SPLIT_FINAL)},
                    _HERE, self.out_dir, sys.executable or "python",
                    progress=self.log)
                v3_rows = v3_control_metrics(
                    self.v3_res,
                    {ph: len(self.periods.get(ph, []))
                     for ph in ("IS", "CV", "FINAL", "ALL")})
                self._prepare_v3_trades()
                write_csv(self.out_dir / "v3_control_trades.csv",
                          self.v3_trades_all)
            except Exception as exc:
                self.error("контроль V3 не выполнен: %s" % exc)
                v3_rows = []
        else:
            v3_rows = []
        for r in v3_rows:
            r["group"] = "V3_control"
        all_rows = lab_rows + v3_rows
        write_csv(self.out_dir / "baseline_comparison.csv", all_rows)
        # Воронка сигналов.
        v3_rejects = {ph: data.get("rejects", [])
                      for ph, data in self.v3_res.items()}
        funnel = signal_funnel_rows(res, v3_rejects)
        write_csv(self.out_dir / "signal_funnel.csv", funnel)
        # Задержки входа.
        delay_rows = stage_f_delay_rows(res, specs, self.v3_trades_all)
        write_csv(self.out_dir / "entry_delay_analysis.csv", delay_rows)
        # Выбор базовой модели входа для этапов D/G/H (фиксированное правило).
        is_dates = self.periods[SPLIT_IS]
        cands = [s for s in specs if s.tag in ("C", "V3PORT")]
        best = select_best_spec(cands, res, is_dates)
        if best is None:
            # ни одна модель не прошла порог — берём максимум net
            best_net = None
            for s in cands:
                ts = [t for t in res.trades[s.name] if t["date"] in is_dates]
                m = compute_metrics(ts, len(is_dates))
                if best_net is None or m["net"] > best_net:
                    best_net = m["net"]
                    best = s.name
        self.best_entry_name = best
        self.log("  лучшая базовая модель входа (IS): %s" % best)

    def _prepare_v3_trades(self) -> None:
        """Сделки реального V3 с привязкой к движениям (для задержек)."""
        self.v3_trades_all = []
        assert self.res_base is not None
        for phase, data in self.v3_res.items():
            for t in data["trades"]:
                if t.get("phase") != "MAIN":
                    continue
                label = "V3_%s_%s" % (t.get("entry_mode"),
                                      t.get("filter_set"))
                if t.get("entry_mode") == "D" and t.get("filter_set") == \
                        "NONE":
                    label = "V3_D_noADX"
                try:
                    et = datetime.fromisoformat(
                        t["entry_time"]).astimezone(
                        core.MSK).replace(tzinfo=None)
                    st_ = datetime.fromisoformat(
                        t["signal_time"]).astimezone(
                        core.MSK).replace(tzinfo=None)
                except Exception:
                    continue
                tr = dict(t)
                tr["_label"] = label
                tr["_phase"] = phase
                tr["date"] = t["date"]
                try:
                    tr["_hold_min"] = round(
                        (et - st_).total_seconds() / 60.0, 1)
                except Exception:
                    tr["_hold_min"] = None
                mv = None
                for m in self.res_base.moves_by_date.get(t["date"], []):
                    if m["start_time"] <= et <= m["end_time"] + \
                            timedelta(minutes=1) or (
                            0 <= (m["start_time"] - et).total_seconds()
                            <= 15 * 60):
                        mv = m
                        break
                if mv is not None:
                    size = mv["high"] - mv["low"]
                    tr["_move"] = mv
                    tr["_entry_delay"] = int(
                        (et - mv["start_time"]).total_seconds())
                    tr["_signal_delay"] = int(
                        (st_ - mv["start_time"]).total_seconds())
                    tr["_part_passed"] = round(
                        (float(t["entry_price"]) - mv["low"]) / size, 4) \
                        if size > 0 else None
                    net = core._f(t.get("net_pnl_per_share"))
                    tr["_capture"] = round(net / size, 4) if (size > 0
                                                              and net) \
                        else None
                self.v3_trades_all.append(tr)

    # ------------------------------------------------------------------ 5
    def stage_filters(self) -> None:
        assert self.res_base is not None
        self.log("Этап 5/10. Этап D: последовательное подключение "
                 "фильтров (база: %s)..." % self.best_entry_name)
        base = next((s for s in stage_c_specs()
                     + sequence_variant_specs()
                     if s.name == self.best_entry_name), None)
        if base is None:
            self.error("базовая модель %s не найдена" % self.best_entry_name)
            return
        f_specs = stage_d_filter_specs(base)
        res = run_variants([base] + f_specs, self.dates, self.data_dir,
                           self.cache, collect_moves=False,
                           progress=self.progress)
        base_trades = res.trades[base.name]
        rows = counterfactual_filter_rows(base_trades, f_specs, res,
                                          self.periods)
        write_csv(self.out_dir / "indicator_comparison.csv", rows)
        # Заблокированные кандидаты с виртуальным моделированием (§18 ТЗ):
        # независимые гипотетические сделки, не смешиваются с результатами.
        blocked: List[Tuple[str, Dict]] = []
        for fs in f_specs:
            for t in base_trades:
                snap = {k: v for k, v in t.items()
                        if k in ("rsi14", "adx14", "adx_prev1", "rel_vol",
                                 "atr_pct", "atr_pct_avg20", "body_ratio",
                                 "clv", "range20_pct", "vwap", "close",
                                 "ema200", "st_flips_3h", "up_shadow_ratio",
                                 "hh20")}
                if check_filter_row(fs, snap) is not None:
                    blocked.append((fs.name.split("+", 1)[1], t))
        write_csv(self.out_dir / "blocked_candidates.csv",
                  blocked_candidate_rows(base_trades, blocked))
        self.res_filter = res

    # ------------------------------------------------------------------ 6
    def stage_breakouts(self) -> None:
        self.log("Этап 6/10. Этап E: защита от ложных пробоев...")
        specs = stage_e_specs()
        res = run_variants(specs, self.dates, self.data_dir, self.cache,
                           collect_moves=False, progress=self.progress)
        rows = stage_e_rows(res, specs, self.periods)
        write_csv(self.out_dir / "false_breakout_analysis.csv", rows)
        self.res_breakout = res

    # ------------------------------------------------------------------ 7
    def stage_exits(self) -> None:
        assert self.res_base is not None
        self.log("Этап 7/10. Этап G: модели выхода (вход: %s)..."
                 % self.best_entry_name)
        base = next((s for s in stage_c_specs() + sequence_variant_specs()
                     if s.name == self.best_entry_name), None)
        if base is None:
            self.error("базовая модель %s не найдена" % self.best_entry_name)
            return
        g_specs = stage_g_specs(base.entry)
        # фильтры и риск базы сохраняем, меняем только сопровождение
        for s in g_specs:
            s.filters = dict(base.filters)
            s.sl = dict(base.sl)
        res = run_variants(g_specs, self.dates, self.data_dir, self.cache,
                           collect_moves=False, progress=self.progress)
        rows = stage_g_rows(res, g_specs, self.periods)
        write_csv(self.out_dir / "exit_comparison.csv", rows)
        t_rows = trailing_analysis_rows(
            res, g_specs[:1] + g_specs[5:8], self.cache, self.data_dir)
        write_csv(self.out_dir / "trailing_analysis.csv", t_rows)
        self.res_exit = res
        # лучший выход по IS (фиксированное правило).
        best_exit = select_best_spec(g_specs, res, self.periods[SPLIT_IS])
        if best_exit is None:
            best_exit = base.name
        self.best_exit_name = best_exit
        self.log("  лучший вариант выхода (IS): %s" % best_exit)

    # ------------------------------------------------------------------ 8
    def stage_params(self) -> None:
        assert self.res_base is not None
        self.log("Этап 8/10. Этап H: ограниченный подбор параметров "
                 "(только IS-период)...")
        base = self._assemble_best_spec()
        if base is None:
            self.error("не удалось собрать базовую спецификацию")
            return
        h_specs = stage_h_specs(base)
        is_dates = self.periods[SPLIT_IS]
        res = run_variants([base] + h_specs, is_dates, self.data_dir,
                           self.cache, collect_moves=False,
                           progress=self.progress)
        rows = []
        base_m = compute_metrics(
            [t for t in res.trades[base.name]], len(is_dates))
        rows.append({"experiment": "base", "params": "база",
                     "reason": "выбранные ранее значения",
                     "trades": base_m["trades"], "net_rub": base_m["net"],
                     "pf": base_m["profit_factor"], "dd": base_m[
                         "max_drawdown"], "wr": base_m["win_rate"],
                     "cv_net": None, "cv_pf": None})
        for s in h_specs:
            m = compute_metrics(res.trades[s.name], len(is_dates))
            rows.append({"experiment": s.name.replace(base.name + "_H_", ""),
                         "params": s.hypothesis.split("[")[-1].rstrip("]"),
                         "reason": "однофакторная чувствительность",
                         "trades": m["trades"], "net_rub": m["net"],
                         "pf": m["profit_factor"], "dd": m["max_drawdown"],
                         "wr": m["win_rate"], "cv_net": None, "cv_pf": None})
        write_csv(self.out_dir / "parameter_experiments.csv", rows)
        # Проверка выбранного набора на CV (без подгонки).
        cv_dates = self.periods[SPLIT_CV]
        best_h = select_best_spec([base] + h_specs, res, is_dates) or base.name
        cv_res = run_variants(
            [s for s in [base] + h_specs if s.name == best_h][0:1],
            cv_dates, self.data_dir, self.cache, collect_moves=False)
        cv_m = compute_metrics(cv_res.trades[best_h], len(cv_dates))
        for r in rows:
            if r["experiment"] == best_h.replace(base.name + "_H_", "") \
                    or best_h == base.name:
                r["cv_net"] = round(cv_m["net"], 4)
                r["cv_pf"] = cv_m["profit_factor"]
        write_csv(self.out_dir / "parameter_experiments.csv", rows)
        self.tuned_name = best_h
        self.log("  выбранная комбинация параметров: %s (CV net %.2f)"
                 % (best_h, cv_m["net"]))

    def _assemble_best_spec(self) -> Optional[StrategySpec]:
        """Собрать текущую лучшую спецификацию: вход из C + выход из G
        + параметры из H (если уже выбраны)."""
        all_specs = stage_c_specs() + sequence_variant_specs()
        base = next((s for s in all_specs
                     if s.name == self.best_entry_name), None)
        if base is None:
            return None
        spec = StrategySpec(
            name="%s_TUNED" % base.name, tag="H",
            hypothesis=base.hypothesis + " + лучший выход/параметры",
            entry=dict(base.entry), filters=dict(base.filters),
            sl=dict(base.sl), be=dict(base.be), ts=dict(base.ts))
        # применить лучший выход этапа G, если он уже определён
        if getattr(self, "best_exit_name", ""):
            g = stage_g_specs(base.entry)
            ex = next((s for s in g if s.name == self.best_exit_name), None)
            if ex is not None:
                spec.sl = dict(ex.sl)
                spec.be = dict(ex.be)
                spec.ts = dict(ex.ts)
                spec.impulse_exit = dict(ex.impulse_exit)
        return spec

    # ------------------------------------------------------------------ 9
    def stage_final(self) -> None:
        self.log("Этап 9/10. Финальные кандидаты, устойчивость, "
                 "walk-forward...")
        assert self.res_base is not None
        tuned = self._assemble_best_spec()
        c_specs = stage_c_specs() + sequence_variant_specs()
        is_dates = self.periods[SPLIT_IS]
        # Правило отбора кандидатов (фиксировано заранее):
        # 1) лучшая по IS среди моделей C/V3PORT с >= 10 сделками на IS;
        # 2) лучший вариант выхода G на лучшем входе;
        # 3) настроенная версия (H);
        # 4-5) два лучших оставшихся по IS.
        def is_net(name: str) -> float:
            ts = [t for t in self.res_base.trades.get(name, [])
                  if t["date"] in is_dates]
            return compute_metrics(ts, len(is_dates))["net"]

        pool = [s.name for s in c_specs]
        ranked = sorted(pool, key=lambda n: -(is_net(n) or -1e9))
        picked = []
        for n in ranked:
            if n not in picked:
                picked.append(n)
            if len(picked) == 2:
                break
        names = []
        if self.best_entry_name not in picked:
            names.append(self.best_entry_name)
        if tuned is not None:
            names.append(tuned.name)
        names.extend(picked)
        names.extend([self.best_entry_name + "+" + f for f in
                      ("RSI_min50", "Volume_min13")])
        seen = set()
        final_names = []
        for n in names:
            if n not in seen:
                seen.add(n)
                final_names.append(n)
            if len(final_names) >= 5:
                break
        self.final_specs = [s for s in c_specs if s.name in final_names]
        if tuned is not None and tuned.name in final_names:
            self.final_specs.append(tuned)
        # фильтрованные варианты
        base = next((s for s in c_specs
                     if s.name == self.best_entry_name), None)
        if base is not None:
            for fs in stage_d_filter_specs(base):
                if fs.name in final_names and fs not in self.final_specs:
                    self.final_specs.append(fs)
        self.log("  кандидаты: %s" % ", ".join(s.name for s
                                               in self.final_specs))
        res = run_variants(self.final_specs, self.dates, self.data_dir,
                           self.cache, collect_moves=True,
                           progress=self.progress)
        annotate_trades_with_moves(res)
        self.res_final = res
        rows = strategy_rows_for_csv(res, self.final_specs, self.periods)
        # добавить контроль V3 по тем же периодам
        v3_rows = v3_control_metrics(
            self.v3_res,
            {ph: len(self.periods.get(ph, []))
             for ph in ("IS", "CV", "FINAL", "ALL")}) if self.v3_res else []
        write_csv(self.out_dir / "strategy_ranking.csv", rows)
        # устойчивость (включая контроль V3 по его собственным сделкам)
        rb = []
        for s in self.final_specs:
            rb.extend(robustness_rows(res.trades[s.name], s.name))
        by_label: Dict[str, List[Dict]] = {}
        for vt in self.v3_trades_all:
            by_label.setdefault(vt["_label"], []).append(vt)
        for label, vts in by_label.items():
            rb.extend(robustness_rows(
                [dict(t, net_rub=core._f(t.get("net_pnl_per_share")) or 0.0)
                 for t in vts], label + "_V3"))
        write_csv(self.out_dir / "robustness.csv", rb)
        # ежедневные и помесячные результаты
        daily = self._daily_rows(res)
        write_csv(self.out_dir / "daily_results.csv", daily)
        monthly = self._monthly_rows(res)
        write_csv(self.out_dir / "monthly_results.csv", monthly)
        # walk-forward (финальный период не участвует)
        wf = []
        if len(self.periods[SPLIT_IS]) >= 6:
            is_d = self.periods[SPLIT_IS]
            cv_d = self.periods[SPLIT_CV]
            mid = len(is_d) // 2
            folds = [("wf1", is_d[:mid], is_d[mid:]),
                     ("wf2", is_d, cv_d)]
            wf = walk_forward_rows(self.final_specs, res, folds)
        write_csv(self.out_dir / "walk_forward.csv", wf)
        # все сделки кандидатов
        all_trades = []
        for s in self.final_specs:
            all_trades.extend(res.trades[s.name])
        all_trades.sort(key=lambda t: (t["date"], t["entry_time"]))
        write_csv(self.out_dir / "trades.csv", all_trades)
        self.summary_facts["final_res"] = res

    def _daily_rows(self, res: RunResult) -> List[Dict]:
        rows = []
        for s in self.final_specs:
            by_date: Dict[str, List[Dict]] = {}
            for t in res.trades[s.name]:
                by_date.setdefault(t["date"], []).append(t)
            for d in self.dates:
                ts = by_date.get(d, [])
                m = compute_metrics(ts, 1)
                rows.append({
                    "strategy": s.name, "date": d, "phase": core.period_of(
                        d, self.periods), "trades": m["trades"],
                    "net_rub": round(m["net"], 4),
                    "wins": m["wins"], "losses": m["losses"],
                })
        return rows

    def _monthly_rows(self, res: RunResult) -> List[Dict]:
        rows = []
        for s in self.final_specs:
            by_month: Dict[str, List[Dict]] = {}
            ndays: Dict[str, int] = {}
            for d in self.dates:
                by_month.setdefault(d[:7], [])
                ndays[d[:7]] = ndays.get(d[:7], 0) + 1
            for t in res.trades[s.name]:
                by_month.setdefault(t["date"][:7], []).append(t)
            for mth, ts in sorted(by_month.items()):
                m = compute_metrics(ts, ndays.get(mth, 1))
                rows.append({
                    "strategy": s.name, "month": mth,
                    "trades": m["trades"], "net_rub": round(m["net"], 4),
                    "pf": m["profit_factor"], "wr": m["win_rate"],
                    "dd": round(m["max_drawdown"], 4),
                })
        return rows

    # ------------------------------------------------------------------
    # Графики (§22 ТЗ)
    # ------------------------------------------------------------------

    def _make_charts(self) -> None:
        self.charts_dir.mkdir(parents=True, exist_ok=True)
        res = getattr(self, "res_final", None)
        if res is None:
            return
        made = 0
        # 1. Кривые капитала кандидатов + V3 контроль.
        eq = {s.name: res.trades[s.name] for s in self.final_specs}
        if chart_equity(eq, self.charts_dir / "equity_curves.png",
                        "Кумулятивный чистый результат, руб/акц"):
            made += 1
        # 2. Помесячные результаты.
        if chart_monthly_net(self._monthly_rows(res),
                             self.charts_dir / "monthly_net.png"):
            made += 1
        # 3. Воронка сигналов.
        funnel_rows = self._read_csv("signal_funnel.csv")
        if funnel_rows and chart_funnel(funnel_rows,
                                        self.charts_dir / "signal_funnel.png"):
            made += 1
        # 4. Лучшие/худшие сделки и особые примеры каждого кандидата.
        for s in self.final_specs[:3]:
            trades = sorted(res.trades[s.name], key=lambda t: t["net_rub"])
            picks = [("worst", trades[0])] if trades else []
            if len(trades) > 1:
                picks.append(("best", trades[-1]))
            if len(trades) > 2:
                picks.append(("worst2", trades[1]))
            for kind, t in picks:
                day = self.cache.get(
                    t["date"], find_tick_file(self.data_dir, t["date"]))
                panel = core.IndicatorPanel()
                dr = core.build_day_rows(day, panel, None)
                if chart_trade_example(
                        day, dr, t,
                        self.charts_dir / ("trade_%s_%s_%s.png"
                                           % (s.name[:24], t["date"], kind)),
                        title="%s (%s)" % (s.name, kind)):
                    made += 1
        # 5. Поздний вход: сделка с максимальной пройденной частью движения.
        all_tr = [t for s in self.final_specs for t in res.trades[s.name]
                  if t.get("part_of_move_passed_pct") is not None]
        if all_tr:
            late = max(all_tr, key=lambda t: t["part_of_move_passed_pct"])
            day = self.cache.get(late["date"],
                                 find_tick_file(self.data_dir, late["date"]))
            dr = core.build_day_rows(day, core.IndicatorPanel(), None)
            if chart_trade_example(day, dr, late,
                                   self.charts_dir / "example_late_entry.png",
                                   title="поздний вход"):
                made += 1
        # 6. Долгое удержание: сделка с максимальной длительностью.
        if all_tr:
            long_t = max(
                [t for s in self.final_specs for t in res.trades[s.name]],
                key=lambda t: t.get("hold_min", 0))
            day = self.cache.get(long_t["date"],
                                 find_tick_file(self.data_dir, long_t["date"]))
            dr = core.build_day_rows(day, core.IndicatorPanel(), None)
            if chart_trade_example(
                    day, dr, long_t,
                    self.charts_dir / "example_long_hold.png",
                    title="долгое удержание"):
                made += 1
        # 7. Преждевременный выход (по trailing_analysis).
        ta = self._read_csv("trailing_analysis.csv")
        prem = [r for r in ta if str(
            r.get("exit_after_move_continued")) == "True"]
        if prem:
            r0 = sorted(prem, key=lambda r: -core._f(r.get("net_rub")))[0]
            day = self.cache.get(
                r0["date"], find_tick_file(self.data_dir, r0["date"]))
            dr = core.build_day_rows(day, core.IndicatorPanel(), None)
            fake = {"entry_time": r0["entry_time"],
                    "exit_time": r0["exit_time"],
                    "entry_price": 0.0, "exit_price": 0.0,
                    "initial_stop": 0.0, "net_rub": core._f(
                        r0.get("net_rub")) or 0.0,
                    "exit_reason": r0.get("exit_reason") or "",
                    "be_active": r0.get("be_active") == "True",
                    "date": r0["date"]}
            tr = next((t for s in self.final_specs
                       for t in res.trades[s.name]
                       if t["date"] == r0["date"]
                       and t["entry_time"] == r0["entry_time"]), None)
            if tr is not None and chart_trade_example(
                    day, dr, tr,
                    self.charts_dir / "example_premature_exit.png",
                    title="преждевременный выход"):
                made += 1
        # 8. Ложный пробой (этап E): убыточная сделка базы E0.
        if getattr(self, "res_breakout", None) is not None:
            e0 = self.res_breakout.trades.get("E0_base_tick", [])
            losers = [t for t in e0 if t["exit_reason"] == "INITIAL_SL"]
            if losers:
                t = losers[len(losers) // 2]
                day = self.cache.get(t["date"],
                                     find_tick_file(self.data_dir, t["date"]))
                dr = core.build_day_rows(day, core.IndicatorPanel(), None)
                if chart_trade_example(
                        day, dr, t,
                        self.charts_dir / "example_false_breakout.png",
                        title="ложный пробой (база E0)"):
                    made += 1
        self.log("  графиков создано: %d" % made)

    def _read_csv(self, name: str) -> List[Dict]:
        p = self.out_dir / name
        if not p.is_file():
            return []
        import csv as _csv
        with p.open("r", newline="", encoding="utf-8-sig") as f:
            return list(_csv.DictReader(f))

    # ------------------------------------------------------------------
    # Итоговый отчёт на русском (§28 ТЗ)
    # ------------------------------------------------------------------

    def _write_summary(self) -> None:
        from vkco_discovery_lab_summary import build_summary
        text = build_summary(self)
        (self.out_dir / "summary_ru.txt").write_text(
            text, encoding="utf-8")

    # ------------------------------------------------------------------
    # config_used.json и итоговый архив
    # ------------------------------------------------------------------

    def _write_config(self) -> None:
        cfg = {
            "lab": "VKCO Strategy Discovery Lab",
            "generated_msk": datetime.now().isoformat(),
            "dates": self.dates,
            "periods": self.periods,
            "want_days": self.want_days,
            "costs": {"commission_buy": core.COMMISSION_BUY,
                      "commission_sell": core.COMMISSION_SELL,
                      "slippage_buy": core.SLIPPAGE_BUY,
                      "slippage_sell": core.SLIPPAGE_SELL},
            "session": {"start": "07:00", "force_close": "22:59"},
            "move_detection": {"tau": core.MOVE_TAU,
                               "giveback": core.MOVE_GIVEBACK,
                               "sensitivity": list(core.MOVE_TAU_SENS)},
            "entry_models": [s.name for s in stage_c_specs()],
            "sequence_variants": [s.name for s in sequence_variant_specs()],
            "filters_stage_d": ["RSI_min50", "RSI_band", "ADX_A25",
                                "ADX_rising20", "VWAP_above", "EMA200_above",
                                "ATR_expansion", "Volume_min13", "Body_min50"],
            "breakout_protection": [s.name for s in stage_e_specs()],
            "exit_variants": [s.name for s in stage_g_specs({})],
            "selection_rule": "максимум net на IS при сделках >= 20 и PF > 1",
            "final_candidates": [s.name for s in self.final_specs],
            "best_entry_model": self._cfg_best("entry"),
            "best_exit_model": self._cfg_best("exit"),
            "tuned_model": self._cfg_best("tuned"),
            "v3_control_variants": [v[0] for v in core.V3_VARIANTS],
            "environment": {"python": sys.version.split()[0],
                            "platform": sys.platform},
        }
        (self.out_dir / "config_used.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2),
            encoding="utf-8")

    def _cfg_best(self, kind: str) -> str:
        """Имя лучшей модели этапа (из памяти или из CSV-отчётов)."""
        attr = {"entry": "best_entry_name", "exit": "best_exit_name",
                "tuned": "tuned_name"}[kind]
        val = getattr(self, attr, "") or ""
        if val:
            return val
        try:
            if kind == "exit":
                rows = [r for r in self._read_csv("exit_comparison.csv")
                        if r.get("phase") == "IS"]
                if rows:
                    return max(rows, key=lambda r: _cf(
                        r.get("net_rub")) or -1e9).get("exit_variant", "")
            if kind == "entry":
                rows = [r for r in self._read_csv("baseline_comparison.csv")
                        if r.get("phase") == "IS"
                        and not (r.get("strategy") or
                                 "").startswith("V3_")]
                if rows:
                    return max(rows, key=lambda r: _cf(
                        r.get("net_rub") or r.get("net"))
                        or -1e9).get("strategy", "")
            if kind == "tuned":
                for s in self.final_specs:
                    if s.name.endswith("_TUNED"):
                        return s.name
        except Exception:
            pass
        return ""

    def _make_zip(self) -> None:
        self._write_config()
        zip_path = self.out_dir.parent / "vkco_discovery_lab.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(self.out_dir.rglob("*")):
                if p.is_file() and not p.name.startswith(".stage"):
                    zf.write(p, p.relative_to(self.out_dir.parent))
        self.log("  архив: %s" % zip_path)

    def _rehydrate(self) -> None:
        """Восстановить состояние из CSV после --from-stage 10.

        Требование ТЗ: продолжение с сохранённого этапа. Читает trades.csv,
        data_coverage.csv и market_opportunities.csv; спецификации
        кандидатов восстанавливаются по именам.
        """
        trades = self._read_csv("trades.csv")
        if not trades:
            self.error("нет trades.csv для восстановления состояния")
            return
        if getattr(self, "res_final", None) is not None:
            self._rehydrate_facts_only()
            return
        num_fields = ("entry_price", "exit_price", "initial_stop",
                      "risk_pct", "gross_rub", "net_rub", "commission_rub",
                      "slippage_rub", "net_pct", "mfe_rub", "mae_rub",
                      "giveback_rub", "hold_min", "move_capture_pct",
                      "part_of_move_passed_pct", "move_size_pct")
        res = RunResult()
        res.n_days = len(self.dates)
        for t in trades:
            t2 = dict(t)
            for k in num_fields:
                if t2.get(k) in (None, ""):
                    t2[k] = None
                else:
                    try:
                        t2[k] = float(t2[k])
                    except (TypeError, ValueError):
                        t2[k] = None
            res.trades.setdefault(t2["strategy"], []).append(t2)
        pool = stage_c_specs() + sequence_variant_specs()
        # лучший выход этапа G по exit_comparison.csv (IS) — для TUNED
        best_exit = None
        try:
            ex_rows = self._read_csv("exit_comparison.csv")
            is_ex = [r for r in ex_rows if r.get("phase") == "IS"]
            if is_ex:
                best_exit = max(is_ex, key=lambda r: _cf(
                    r.get("net_rub")) or -1e9).get("exit_variant")
        except Exception:
            best_exit = None
        g_map = {}
        if best_exit:
            g_probe = stage_g_specs({"type": "rehydrated"})
            g_map = {s.name: s for s in g_probe}
        names = list(dict.fromkeys(t["strategy"] for t in trades))
        specs = []
        for n in names:
            s = next((x for x in pool if x.name == n), None)
            if s is None and n.endswith("_TUNED"):
                base = next((x for x in pool
                             if x.name == n[:-len("_TUNED")]), None)
                if base is not None:
                    s = StrategySpec(
                        name=n, tag="H",
                        hypothesis=base.hypothesis
                        + " + лучший выход этапа G (%s)" % best_exit,
                        entry=dict(base.entry), filters=dict(base.filters),
                        sl=dict(base.sl), be=dict(base.be),
                        ts=dict(base.ts))
                    ex = g_map.get(best_exit)
                    if ex is not None:
                        s.sl, s.be, s.ts = dict(ex.sl), dict(ex.be), \
                            dict(ex.ts)
                        s.impulse_exit = dict(ex.impulse_exit)
            if s is None and "+" in n:
                base = next((x for x in pool
                             if x.name == n.split("+")[0]), None)
                if base is not None:
                    fs = stage_d_filter_specs(base)
                    s = next((x for x in fs if x.name == n), None)
            if s is None:
                s = StrategySpec(name=n, tag="?",
                                  hypothesis="восстановлено из trades.csv")
            specs.append(s)
        self.final_specs = specs
        self.res_final = res
        self.summary_facts["final_res"] = res
        self._rehydrate_facts_only()

    def _rehydrate_facts_only(self) -> None:
        """Восстановить только сводные факты (покрытие, движения) из CSV."""
        # покрытие данных
        rows = self._read_csv("data_coverage.csv")
        ok = [r for r in rows if r.get("status") == "OK"]
        try:
            self.summary_facts["coverage"] = {
                "first_date": self.dates[0], "last_date": self.dates[-1],
                "n_days": len(self.dates), "n_ok_days": len(ok),
                "n_full_days": sum(
                    1 for r in ok if (r.get("first_msk") or "99") <= "07:05"
                    and (r.get("last_msk") or "00") >= "23:40"),
                "n_incomplete_days": len(ok) - sum(
                    1 for r in ok if (r.get("first_msk") or "99") <= "07:05"
                    and (r.get("last_msk") or "00") >= "23:40"),
                "total_candles": sum(int(float(r.get("candles") or 0))
                                      for r in ok),
                "total_ticks": sum(int(float(r.get("ticks") or 0))
                                   for r in ok),
            }
        except Exception as exc:
            self.error("восстановление покрытия: %s" % exc)
        # факты по движениям
        mv = self._read_csv("market_opportunities.csv")
        move_rows = [r for r in mv if r.get("row_type") == "move"]
        bench = [r for r in mv if r.get("row_type") == "day_benchmark"]
        real = [float(r["ref_net_rub"]) for r in move_rows
                if r.get("ref_net_rub") not in (None, "")]
        ideal = [float(r["ideal_sum_rub"]) for r in bench
                 if r.get("ideal_sum_rub") not in (None, "")]
        parts = [float(r["ref_part_passed_at_entry"]) for r in move_rows
                 if r.get("ref_part_passed_at_entry") not in (None, "")]
        durs = [float(r["duration_min"]) for r in move_rows
                if r.get("duration_min") not in (None, "")]
        self.summary_facts["moves"] = {
            "moves_total": len(move_rows),
            "moves_per_day": len(move_rows) / max(len(self.dates), 1),
            "realistic_sum": sum(real), "ideal_sum": sum(ideal),
            "avg_part_passed": (sum(parts) / len(parts)) if parts else None,
            "avg_duration": (sum(durs) / len(durs)) if durs else None,
        }

    # ----------------------------------------------------------------- 10
    def stage_reports(self) -> None:
        self.log("Этап 10/10. Графики, итоговый отчёт, ZIP...")
        self._rehydrate()
        if self.make_charts:
            self._make_charts()
        self._write_summary()
        self.write_errors_log()
        self._make_zip()
        self.log("Готово за %.1f мин. Отчёты: %s" % (
            (time.time() - self.t_start) / 60.0, self.out_dir))


def _cf(x) -> Optional[float]:
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


def check_filter_row(fs: StrategySpec, snap: Dict) -> Optional[str]:
    """Причина блокировки по значениям на входе (контрфакт этапа D)."""
    return core.check_filters(fs.filters, snap)


def main(argv: Optional[List[str]] = None) -> int:
    _stdout_enc()
    parser = argparse.ArgumentParser(
        prog="run_vkco_discovery_lab.py",
        description="VKCO Strategy Discovery Lab — поиск эффективной "
                    "внутридневной стратегии VKCO на исторических данных "
                    "(только виртуальные сделки).")
    parser.add_argument("--from-stage", type=int, default=1,
                        help="перезапустить с этапа N (1-10)")
    parser.add_argument("--stages", type=int, default=10,
                        help="выполнить этапы до N включительно")
    parser.add_argument("--data-dir", default=str(_HERE / "data"),
                        help="каталог данных (по умолчанию data)")
    parser.add_argument("--output", default=str(_HERE / OUT_DIR_NAME),
                        help="каталог отчётов")
    parser.add_argument("--want-days", type=int, default=180,
                        help="максимум торговых дней (свежие)")
    parser.add_argument("--no-v3", action="store_true",
                        help="не запускать контроль V3 (быстрее)")
    parser.add_argument("--no-charts", action="store_true",
                        help="не строить графики (matplotlib не нужен)")
    args = parser.parse_args(argv)

    lab = Lab(Path(args.data_dir), Path(args.output), args.want_days,
              run_v3=not args.no_v3, make_charts=not args.no_charts)
    if not lab.prepare():
        lab.write_errors_log()
        return 2
    if args.from_stage > 1:
        for i, st in enumerate(STAGES, 1):
            if i >= args.from_stage:
                m = lab.marker(st)
                if m.exists():
                    m.unlink()
    handlers = {
        "coverage": lab.stage_coverage, "moves": lab.stage_moves,
        "features": lab.stage_features, "baseline": lab.stage_baseline,
        "filters": lab.stage_filters, "breakouts": lab.stage_breakouts,
        "exits": lab.stage_exits, "params": lab.stage_params,
        "final": lab.stage_final, "reports": lab.stage_reports,
    }
    for i, st in enumerate(STAGES, 1):
        if i > args.stages:
            break
        if lab.done(st):
            lab.log("этап %d (%s) уже выполнен — пропуск" % (i, st))
            continue
        try:
            handlers[st]()
            lab.finish(st)
        except Exception as exc:
            import traceback
            lab.error("этап %s: %s" % (st, exc))
            lab.error(traceback.format_exc()[-1500:])
            lab.write_errors_log()
            return 1
    lab.write_errors_log()
    return 0


if __name__ == "__main__":
    sys.exit(main())
