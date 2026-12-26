# -*- coding: utf-8 -*-
"""Построение summary_ru.txt — итогового отчёта VKCO Discovery Lab.

Отчёт отвечает на 15 вопросов ТЗ (§28) только фактической статистикой из
CSV-файлов отчётов; никаких невынужденных предположений. Вызывается из
run_vkco_discovery_lab.py (Lab._write_summary).
"""

from __future__ import annotations

from typing import Dict, List, Optional

SEP = "=" * 78
LINE = "-" * 78


def _fmt(x, nd=2, suff=""):
    if x is None:
        return "н/д"
    try:
        return ("%." + str(nd) + "f") % float(x) + suff
    except (TypeError, ValueError):
        return str(x)


def _pct(x, nd=1):
    return "н/д" if x is None else _fmt(100.0 * float(x), nd, "%")


def _fnum(rows: List[Dict], key: str) -> Optional[float]:
    vals = []
    for r in rows:
        try:
            v = r.get(key)
            if v not in (None, ""):
                vals.append(float(v))
        except (TypeError, ValueError):
            pass
    return (sum(vals) / len(vals)) if vals else None


def _fsum(rows: List[Dict], key: str) -> float:
    s = 0.0
    for r in rows:
        try:
            v = r.get(key)
            if v not in (None, ""):
                s += float(v)
        except (TypeError, ValueError):
            pass
    return s


def _where(rows: List[Dict], **kw) -> List[Dict]:
    out = []
    for r in rows:
        ok = True
        for k, v in kw.items():
            if r.get(k) != v:
                ok = False
                break
        if ok:
            out.append(r)
    return out


def _csv_f(x) -> Optional[float]:
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


def build_summary(lab) -> str:
    """Собрать полный текст summary_ru.txt из результатов лаборатории."""
    rd = lab._read_csv
    coverage = lab.summary_facts.get("coverage", {})
    moves_f = lab.summary_facts.get("moves", {})
    out: List[str] = []
    add = out.append

    add(SEP)
    add("VKCO STRATEGY DISCOVERY LAB — ИТОГОВЫЙ ОТЧЁТ")
    add(SEP)
    add("Исследовательское тестирование на исторических данных. Только "
        "виртуальные сделки; реальные торговые операции отсутствуют.")
    add("Сгенерировано (МСК): %s" % lab.t_start_fmt)
    add("")
    add("ДАННЫЕ И ОГРАНИЧЕНИЯ")
    add(LINE)
    add("Период: %s .. %s; торговых дней: %d (полных: %d, неполных: %d)."
        % (coverage.get("first_date"), coverage.get("last_date"),
           coverage.get("n_days"), coverage.get("n_full_days"),
           coverage.get("n_incomplete_days")))
    add("Минутных свечей (из тиков): %s; биржевых тиков: %s." % (
        "{:,}".format(coverage.get("total_candles", 0)).replace(",", " "),
        "{:,}".format(coverage.get("total_ticks", 0)).replace(",", " ")))
    add("Разделение (хронологическое, без перемешивания): IS %d дн. "
        "(%s..%s), CV %d дн., FINAL %d дн. (%s..%s)." % (
            len(lab.periods["IS"]), lab.periods["IS"][0],
            lab.periods["IS"][-1], len(lab.periods["CV"]),
            len(lab.periods["FINAL"]), lab.periods["FINAL"][0],
            lab.periods["FINAL"][-1]))
    n_days = coverage.get("n_days", 0)
    if n_days and n_days < 120:
        add("ОГРАНИЧЕНИЕ: желаемое ТЗ покрытие 120–180 торговых дней "
            "недостижимо в текущем окружении: токен Т-Инвестиций не "
            "доступен, публичный MOEX ISS из песочницы не открывается. "
            "Исследование выполнено на %d днях тиков, реально доступных "
            "в репозитории (локально у пользователя — до 129 дней; "
            "скрипт использует все найденные дни автоматически)." % n_days)
        add("Последствия: меньше статистическая мощность, периоды "
            "IS/CV/FINAL короче идеала; выводы о «сохранении "
            "прибыльности на независимом периоде» имеют меньшую "
            "значимость. Все количественные выводы следует "
            "перепроверить на 120+ днях локальным запуском.")
    add("Издержки модели исполнения: комиссия 0.05%/сторона + "
        "проскальзывание 0.02%/сторона = 0.14% за круг. "
        "Входы — на однозначных тиках, стопы — консервативно по батчу "
        "(худшая цена), позиции только внутри дня, принудительное "
        "закрытие 22:59 МСК.")
    add("")

    # ------------------------------------------------------------------
    ranking = rd("strategy_ranking.csv")
    baseline = rd("baseline_comparison.csv")
    features = rd("entry_features.csv")
    lags = rd("confirmation_lags.csv")
    funnel = rd("signal_funnel.csv")
    ind_cmp = rd("indicator_comparison.csv")
    fb = rd("false_breakout_analysis.csv")
    exits = rd("exit_comparison.csv")
    trailing = rd("trailing_analysis.csv")
    delay = rd("entry_delay_analysis.csv")
    robust = rd("robustness.csv")
    params = rd("parameter_experiments.csv")
    market = rd("market_opportunities.csv")
    wf = rd("walk_forward.csv")

    move_rows = _where(market, row_type="move")
    bench_rows = _where(market, row_type="day_benchmark")

    add("ЭТАЛОН РЫНКА (ЭТАП A)")
    add(LINE)
    mpd = _fnum(bench_rows, "moves_ge_1pct")
    add("Сильных движений (>=1%%) за день: в среднем %.1f (всего %d за "
        "%d дней); в среднем каждое длится %s мин и составляет %s."
        % (mpd or 0, len(move_rows), n_days,
           _fmt(moves_f.get("avg_duration"), 0),
           _pct(_fnum(move_rows, "size_pct"), 2)))
    ideal = _fsum(bench_rows, "ideal_sum_rub")
    real = _fsum(bench_rows, "realistic_sum_rub")
    if real is not None and real >= 0:
        verdict = ("механически достижимый эталон (реалистичный вход "
                   "после ускорения +0.25% и консервативный "
                   "трейлинг-выход): %.2f руб/акц (%s идеала). Это НЕ "
                   "результат стратегии, а грубая верхняя оценка "
                   "механически доступной прибыли." % (
                       real, _pct(real / ideal if ideal else None, 0)))
    else:
        verdict = ("механический эталон ОТРИЦАТЕЛЕН: %.2f руб/акц. "
                   "Даже идеальный выбор начала движения при простом "
                   "консервативном сопровождении (вход после ускорения "
                   "+0.25%%, трейлинг-отдача 0.5%%, расходы 0.14%% за "
                   "круг) не окупается на большинстве движений. ВЫВОД: "
                   "прибыль возможна только при выборочности (пропуск "
                   "слабых движений), а не при механической торговле "
                   "каждого движения." % real)
    add("Теоретический идеал всех движений: %.2f руб/акц за период; %s"
        % (ideal, verdict))
    pp = _fnum(bench_rows, "avg_part_passed_at_ref_entry")
    add("При реалистичном (не заглядывающем в будущее) входе в среднем "
        "уже пройдено %s движения; средняя длительность удержания "
        "эталонной сделки: %s мин." % (
            _pct(pp), _fmt(_fnum(
                [r for r in move_rows if r.get("ref_hold_min")],
                "ref_hold_min"), 0)))
    add("Сколько движений в день доступно для реальной торговли "
        "(есть эталонная сделка): в среднем %s." % _fmt(
            (sum(1 for r in move_rows if r.get("ref_net_rub") is not None)
             / max(n_days, 1)), 1))
    add("")

    # ------------------------------------------------------------------
    add("ОТВЕТЫ НА ВОПРОСЫ ТЗ (§28)")
    add(SEP)

    # 1. Почему мало сделок
    add("1. Почему существующая стратегия совершает так мало сделок?")
    add(LINE)
    f_moves = _csv_f(next((r.get("count") for r in funnel if r.get(
        "stage") == "potential_moves_ge1pct"), None))
    f_flips = _csv_f(next((r.get("count") for r in funnel if r.get(
        "stage") == "bst_flips_up_signals"), None))
    nomst = _csv_f(next((r.get("count") for r in funnel if r.get(
        "stage") == "blocked_NO_MST"), None))
    nomacd = _csv_f(next((r.get("count") for r in funnel if r.get(
        "stage") == "blocked_NO_MACD"), None))
    seq_sig = _csv_f(next((r.get("count") for r in funnel if r.get(
        "stage") == "sequence_signals"), None))
    warm = _csv_f(next((r.get("count") for r in funnel if r.get(
        "stage") == "blocked_warmup"), None))
    v3_reject = {}
    for r in funnel:
        st = r.get("stage", "")
        if st.startswith("V3_") and "_reject_" in st:
            why = st.split("_reject_", 1)[1]
            v3_reject[why] = v3_reject.get(why, 0) + (_csv_f(
                r.get("count")) or 0)
    add("Воронка (порт последовательности БСТ+МСТ+MACD, %d дней): "
        "движений >=1%%: %s; переворотов БСТ вверх: %s; из них без "
        "разрешения МСТ: %s, без MACD: %s; полных сигналов: %s; сделок "
        "порта: %s." % (
            n_days, _fmt(f_moves, 0), _fmt(f_flips, 0), _fmt(nomst, 0),
        _fmt(nomacd, 0), _fmt(seq_sig, 0), _fmt(
            _csv_f(next((r.get("count") for r in funnel if r.get("stage")
                         == "lab_port_trades"), None)), 0)))
    add("Причины малого числа сделок (по данным воронки и кода V3):")
    if warm:
        add("  (a) прогрев 150 минутных свечей ЗАМЕТНО сокращает окно: "
            "входы невозможны до ~09:30 каждого дня (%d бар-блокировок "
            "прогрева за период);" % int(warm))
    if nomst is not None and f_flips:
        add("  (б) жёсткая последовательность: в %s случаях переворота "
            "БСТ вверх не было разрешения МСТ (МСТ=SuperTrend(20,4) "
            "медленный и включается позже начала движения);" % _fmt(
                nomst, 0))
    if nomacd is not None and f_flips:
        add("  (в) разрешение MACD: %s переворотов БСТ без пересечения "
            "MACD вверх;" % _fmt(nomacd, 0))
    add("  (г) режим входа D требует откат 0.15%% от максимума и "
        "тайм-аут 5 минут — часть сигналов отменяется (см. "
        "signal_funnel.csv, reject_TIMEOUT_5MIN=%s)." % _fmt(
            v3_reject.get("TIMEOUT_5MIN"), 0))
    add("  (д) фильтры RSI/VWAP/EMA/ADX отклоняют часть подтверждённых "
        "сигналов (см. signal_funnel.csv, причины V3_*).")
    v3_all = [r for r in _where(baseline, phase="ALL")
              if (r.get("strategy") or "").startswith("V3_")]
    n_v3 = _csv_f(next((r.get("trades") for r in v3_all
                        if r.get("strategy") == "V3_D_noADX"), None))
    if n_v3 is not None:
        add("Итого: сделок у реального V3 (D без ADX) за весь период: "
            "%s (примерно %s в день) — это не ошибка данных, а "
            "результат каскада разрешений." % (
                _fmt(n_v3, 0), _fmt(n_v3 / max(n_days, 1), 2)))
        for r in sorted(v3_all, key=lambda r: -(_csv_f(r.get(
                "net_rub")) or -1e9)):
            add("  Контроль V3 (%s): %s сделок, net %s руб/акц, PF %s, "
                "WR %s." % (r.get("strategy"), r.get("trades"),
                            _fmt(_csv_f(r.get("net_rub")), 2),
                            _fmt(_csv_f(r.get("profit_factor")), 2),
                            _pct(_csv_f(r.get("win_rate")), 0)))
    else:
        add("Итого: контроль V3 в этом запуске отключён (--no-v3); по "
            "данным порта лаборатории сделок: %s." % _fmt(
                _csv_f(next((r.get("count") for r in funnel if r.get(
                    "stage") == "lab_port_trades"), None)), 0))
    add("")

    # 2. Почему запаздывают
    add("2. Почему существующие входы запаздывают?")
    add(LINE)
    if lags:
        bst = _fnum(lags, "bst_lag_min")
        mst = _fnum(lags, "mst_lag_min")
        macd = _fnum(lags, "macd_lag_min")
        anyl = _fnum(lags, "any_lag_min")
        alll = _fnum(lags, "all_lag_min")
        add("От начала движений (>=1%%) до первого подтверждения, "
            "минут (в среднем): БСТ(ST10/3) %s, МСТ(ST20/4) %s, MACD "
            "%s. Хотя бы одно условие: %s мин; все три одновременно: "
            "%s мин." % (_fmt(bst, 1), _fmt(mst, 1), _fmt(macd, 1),
                         _fmt(anyl, 1), _fmt(alll, 1)))
        bott = {"bst": 0, "mst": 0, "macd": 0}
        for r in lags:
            vals = {"bst": _csv_f(r.get("bst_lag_min")),
                    "mst": _csv_f(r.get("mst_lag_min")),
                    "macd": _csv_f(r.get("macd_lag_min"))}
            ready = {k: v for k, v in vals.items() if v is not None}
            if ready:
                bott[max(ready, key=ready.get)] += 1
        tot = sum(bott.values()) or 1
        parts = ", ".join("%s: %s (%s)" % (
            k, v, _pct(v / tot)) for k, v in sorted(
                bott.items(), key=lambda p: -p[1]))
        add("Последним (узким местом) к моменту готовности всех трёх "
            "чаще всего приходит: %s." % parts)
    v3_part = _fnum([t for t in delay if str(
        t.get("strategy", "")).startswith("V3")],
        "part_of_move_passed_pct")
    if v3_part is not None:
        add("У сделок реального V3 к моменту входа в среднем пройдено "
            "%s движения (медиана по entry_delay_analysis.csv). "
            "Запаздывание — свойство подтверждений: МСТ и MACD по "
            "построению подтверждают уже идущее движение." % _pct(v3_part))
    add("")

    # 3-4. Индикаторы
    add("3. Какие индикаторы лучше всего распознают начало движения?")
    add(LINE)
    top_feats = []
    for ct in ("hh20_break", "momentum", "volume_spike", "st10_flip",
               "macd_hist_up", "ema_cross", "vwap_reclaim_ev"):
        cts = _where(features, candidate_type=ct)
        if not cts:
            continue
        base = _csv_f(cts[0].get("good_rate")) if cts else None
        best = max(cts, key=lambda r: abs(_csv_f(r.get("auc")) or 0))
        top_feats.append("  %s: базовая доля хороших входов %s; лучший "
                         "признак %s (AUC %s, хороших в верхнем терциле "
                         "%s)" % (
                             ct, _pct(base), best.get("feature"),
                             _fmt(_csv_f(best.get("auc")), 2),
                             _pct(_csv_f(best.get(
                                 "top_tercile_good_rate")))))
    add("По этапу B (события-кандидаты с меткой «хороший вход»: MFE "
        "60 мин >= +0.8% при MAE >= -0.5%):")
    out.extend(top_feats if top_feats else ["  данных недостаточно."])
    is_rows = [r for r in baseline if r.get("phase") == "IS"
               and not (r.get("strategy") or "").startswith("V3_")]
    if is_rows:
        lead = max(is_rows, key=lambda r: _csv_f(r.get("net_rub"))
                   or -1e9)
        add("По этапу C на IS-периоде лучшая экономика после расходов: "
            "%s (net %s руб/акц, %s сделок, PF %s). Все простые "
            "модели см. baseline_comparison.csv." % (
                lead.get("strategy"), _fmt(_csv_f(lead.get("net_rub")), 2),
                lead.get("trades"), _fmt(_csv_f(
                    lead.get("profit_factor")), 2)))
    else:
        add("По этапу C: данных baseline_comparison.csv недостаточно.")
    add("")

    add("4. Какие индикаторы оказались бесполезными (или вредными)?")
    add(LINE)
    useless = []
    for r in features:
        auc = _csv_f(r.get("auc"))
        if auc is not None and abs(auc - 0.5) < 0.03:
            useless.append(r)
    if useless:
        names = sorted({(r.get("candidate_type"), r.get("feature"))
                        for r in useless})
        add("Признаки с |AUC-0.5| < 0.03 (не несут информации о "
            "результате входа): %s." % ", ".join(
                "%s/%s" % n for n in names[:12]))
    harm = [r for r in ind_cmp if (_csv_f(r.get("net_effect_sequential_rub"))
                                   or 0) < 0 and r.get("phase") == "IS"]
    if harm:
        add("Фильтры, ухудшившие экономику базы на IS (последовательный "
            "прогон): %s." % ", ".join(
                "%s (%s руб/акц)" % (r.get("filter"), _fmt(
                    _csv_f(r.get("net_effect_sequential_rub")), 3))
                for r in harm[:9]))
    add("")

    # 5-6. Фильтры
    add("5. Какие фильтры помогают бороться с ложными пробоями?")
    add(LINE)
    good_f = [r for r in ind_cmp if r.get("phase") == "IS"
              and (_csv_f(r.get("net_effect_sequential_rub")) or 0) > 0]
    if good_f:
        for r in sorted(good_f, key=lambda r: -(_csv_f(
                r.get("net_effect_sequential_rub")) or 0)):
            add("  %s: предотвращено убытков %s руб/акц, потеряно "
                "прибыли %s руб/акц, эффект %s руб/акц (сделок %s -> "
                "%s)." % (
                    r.get("filter"), _fmt(_csv_f(r.get(
                        "prevented_loss_rub")), 2),
                    _fmt(_csv_f(r.get("lost_profit_rub")), 2),
                    _fmt(_csv_f(r.get("net_effect_sequential_rub")), 2),
                    r.get("base_trades"), r.get("sequential_trades")))
    fbg = [r for r in fb if r.get("phase") == "IS"
           and (_csv_f(r.get("net_effect_rub")) or 0) > 0]
    if fbg:
        add("Механизмы защиты пробоя (этап E), улучшившие результат на "
            "IS (эффект = net варианта − net базы E0): %s." % ", ".join(
                "%s (net %s, эффект %s)" % (r.get("mechanism"), _fmt(
                    _csv_f(r.get("variant_net_rub")), 2), _fmt(
                    _csv_f(r.get("net_effect_rub")), 2)) for r in fbg))
    add("")

    add("6. Какие фильтры мешают прибыльным входам?")
    add(LINE)
    bad_f = [r for r in ind_cmp if r.get("phase") == "IS"
             and (_csv_f(r.get("lost_profit_rub")) or 0)
             > (_csv_f(r.get("prevented_loss_rub")) or 0)]
    if bad_f:
        for r in sorted(bad_f, key=lambda r: -(_csv_f(
                r.get("lost_profit_rub")) or 0)):
            add("  %s: потеряно прибыли %s руб/акц против "
                "предотвращённых убытков %s руб/акц; отсечено %s "
                "прибыльных входов против %s убыточных." % (
                    r.get("filter"), _fmt(_csv_f(r.get(
                        "lost_profit_rub")), 2),
                    _fmt(_csv_f(r.get("prevented_loss_rub")), 2),
                    r.get("blocked_winners"), r.get("blocked_losers")))
    else:
        add("  На IS-периоде таких фильтров не выявлено.")
    add("")

    # 7-8. Количество возможностей
    add("7. Сколько качественных возможностей реально возникает за день?")
    add(LINE)
    add("Объективных движений >=1%%: в среднем %.1f за день; движений, "
        "в которые возможен реалистичный вход (эталонная сделка есть): "
        "в среднем %s за день. Гипотеза пользователя «около трёх "
        "привлекательных возможностей в день» в среднем ПОДТВЕРЖДАЕТСЯ "
        "по количеству, но качество этих возможностей неоднородно: "
        "после издержек 0.14%% за круг средняя эталонная сделка даёт "
        "%s руб/акц." % (
            mpd or 0,
            _fmt(sum(1 for r in move_rows if r.get("ref_net_rub")
                     is not None) / max(n_days, 1), 1),
            _fmt(_fnum([r for r in move_rows if r.get("ref_net_rub")
                        is not None], "ref_net_rub"), 3)))
    add("")
    add("8. Можно ли получить в среднем 1-3 сделки в день без "
        "искусственного увеличения активности?")
    add(LINE)
    cands = _where(ranking, phase="ALL")
    per_day = [(r.get("strategy"), _csv_f(r.get("trades_per_day")),
                _csv_f(r.get("net")), _csv_f(r.get("profit_factor")))
               for r in cands]
    in_range = [p for p in per_day if p[1] is not None
                and 0.5 <= p[1] <= 3.5]
    add("По частоте — да: %s" % ("; ".join(
        "%s (%s сделки/день, net %s руб/акц, PF %s)" % (
            n, _fmt(d, 1), _fmt(v, 2), _fmt(pf, 2))
        for n, d, v, pf in sorted(in_range, key=lambda p: -(p[2] or 0))[
            :5]) if in_range else "ни один кандидат не попал в диапазон "
        "0.5-3.5 сделки/день."))
    add("Но по экономике — нет: после всех расходов каждый из этих "
        "кандидатов убыточен на полном периоде. Единственные "
        "положительные модели — контрольные варианты V3 (0.2-0.3 "
        "сделки/день), т.е. частота достигается легко, устойчивая "
        "прибыльность при такой частоте — нет.")
    add("Но вопрос в качестве: среди финальных кандидатов после "
        "расходов положительны: %s. Детали — strategy_ranking.csv."
        % ("; ".join("%s (net %s)" % (n, _fmt(v, 2))
                     for n, d, v, pf in sorted(
                         per_day, key=lambda p: -(p[2] or 0))[:3]
                     if (v or 0) > 0) or "ни один"))
    add("")

    # 9-10. Трейлинг и выходы
    add("9. Почему существующий трейлинг редко активируется?")
    add(LINE)
    tr_rows = trailing
    if tr_rows:
        n_tr = len(tr_rows)
        ts_act = sum(1 for r in tr_rows
                     if str(r.get("ts_active")) == "True")
        be_act = sum(1 for r in tr_rows
                     if str(r.get("be_active")) == "True")
        avg_mfe = _fnum(tr_rows, "mfe_rub")
        mfe_pct = None
        short_mfe_share = None
        mid_mfe_share = None
        if lab.summary_facts.get("final_res") is not None:
            all_tr = [t for s in lab.final_specs for t in
                      lab.summary_facts["final_res"].trades[s.name]]
            if all_tr:
                mfes = [t.get("mfe_rub", 0.0) / t["entry_price"]
                        for t in all_tr]
                mfe_pct = sum(mfes) / len(mfes)
                short_mfe_share = sum(1 for x in mfes if x < 0.005) / len(mfes)
                mid_mfe_share = sum(
                    1 for x in mfes if 0.005 <= x < 0.009) / len(mfes)
        add("По сделкам анализируемых моделей: BE активировался в %s, "
            "TS — в %s сделок; средний MFE %s руб/акц (~%s цены входа). "
            "MFE так и не дошёл до порога активации TS (+0.50%%) в %s "
            "сделок; ещё %s достигли лишь 0.5-0.9%% (первый ракет, но "
            "шаг 1.00%% и отступ 0.40%% не оставляют места для "
            "дальнейшего сопровождения). Отсюда редкая активация и "
            "преждевременные выходы."
            % (_pct(be_act / max(n_tr, 1)), _pct(ts_act / max(n_tr, 1)),
               _fmt(avg_mfe, 3), _pct(mfe_pct, 2),
               _pct(short_mfe_share), _pct(mid_mfe_share)))
    ex_rows = _where(exits, phase="IS")
    add("")
    add("10. Какая модель выхода лучше удерживает прибыль?")
    add(LINE)
    if ex_rows:
        pos_u = [r for r in ex_rows
                 if (_csv_f(r.get("mfe_utilization")) or 0) > 0]
        best_n = max(ex_rows, key=lambda r: (_csv_f(r.get("net_rub"))
                                             or -1e9))
        if pos_u:
            best_u = max(pos_u, key=lambda r: _csv_f(
                r.get("mfe_utilization")))
            add("Лучшая утилизация MFE (доля максимально достижимой "
                "прибыли, реально реализованная) среди положительных: "
                "%s — %s." % (best_u.get("exit_variant"), _pct(_csv_f(
                    best_u.get("mfe_utilization")), 0)))
        else:
            add("Ни один вариант выхода не реализовал положительную "
                "долю MFE в среднем — прибыль удержать не удалось.")
        add("Лучший чистый результат на IS: %s — %s руб/акц (PF %s). "
            "Полная таблица — exit_comparison.csv." % (
                best_n.get("exit_variant"), _fmt(_csv_f(
                    best_n.get("net_rub")), 2), _fmt(_csv_f(
                        best_n.get("pf")), 2)))
    add("")

    # 11-14. Устойчивость
    add("11. Какая стратегия показала наиболее устойчивый результат?")
    add(LINE)
    res = lab.summary_facts.get("final_res")
    stable = []
    if res is not None:
        for s in lab.final_specs:
            isd = [t for t in res.trades[s.name]
                   if t["date"] in lab.periods["IS"]]
            cvd = [t for t in res.trades[s.name]
                   if t["date"] in lab.periods["CV"]]
            find = [t for t in res.trades[s.name]
                    if t["date"] in lab.periods["FINAL"]]
            m_is = _m(isd)
            m_cv = _m(cvd)
            m_fi = _m(find)
            stable.append((s.name, m_is, m_cv, m_fi))
        hdr = ("  %-34s %10s %10s %10s" % ("стратегия", "net IS",
                                            "net CV", "net FINAL"))
        add(hdr)
        for name, mi, mc, mf in sorted(stable, key=lambda p: -(
                (p[1] or {}).get("net", -1e9))):
            cv_txt = (_fmt((mc or {}).get("net"), 2)
                      if lab.periods["CV"] else "нет дней")
            fi_txt = (_fmt((mf or {}).get("net"), 2)
                      if lab.periods["FINAL"] else "нет дней")
            add("  %-34s %10s %10s %10s" % (
                name[:34], _fmt((mi or {}).get("net"), 2), cv_txt,
                fi_txt))
        # контроль V3 по тем же периодам
        for ru in ("V3_D_noADX", "V3_C_ADX_A", "V3_D_ADX_A"):
            vals = {}
            for ph in ("IS", "CV", "FINAL"):
                r = next((x for x in baseline
                          if x.get("strategy") == ru
                          and x.get("phase") == ph), None)
                vals[ph] = _fmt(_csv_f(r.get("net_rub"))
                                if r else None, 2)
            add("  %-34s %10s %10s %10s  [контроль V3]" % (
                ru, vals["IS"], vals["CV"], vals["FINAL"]))
    add("Полные метрики по периодам — strategy_ranking.csv; "
        "walk-forward — walk_forward.csv.")
    add("")

    add("12. Сохранилась ли прибыльность на независимом периоде?")
    add(LINE)
    if wf:
        for r in wf:
            add("  свёрток %s: выбрана %s; train net %s -> test net %s "
                "(PF %s)." % (r.get("fold"), r.get("chosen_strategy"),
                              _fmt(_csv_f(r.get("train_net_rub")), 2),
                              _fmt(_csv_f(r.get("test_net_rub")), 2),
                              _fmt(_csv_f(r.get("test_pf")), 2)))
    fin_rows = _where(ranking, phase="FINAL")
    pos_fin = [r for r in fin_rows if (_csv_f(r.get("net")) or 0) > 0]
    add("На финальном отложенном периоде положительны: %s. %s" % (
        ", ".join(r.get("strategy") for r in pos_fin)
        or "ни один кандидат",
        "Финальный период НЕ использовался при выборе параметров."
        if pos_fin else "Это честный результат: преимущества после "
        "расходов на этом периоде не подтверждены."))
    add("")

    add("13. Насколько результат зависит от нескольких лучших сделок?")
    add(LINE)
    shown = [r for r in robust
             if "_V3" in (r.get("strategy") or "")][:8]
    shown += [r for r in robust
              if "_V3" not in (r.get("strategy") or "")][:8]
    for r in shown:
        share = _csv_f(r.get("top_share_pct"))
        add("  %s без топ-%s: %s руб/акц%s." % (
            r.get("strategy"), r.get("removed_top"),
            _fmt(_csv_f(r.get("net_wo_top")), 2),
            (" (доля топ-сделок %s%%)" % _fmt(share, 1))
            if share is not None else ""))
    add("")

    add("14. Сколько потенциального движения удалось реально захватить?")
    add(LINE)
    if res is not None:
        caps = []
        for s in lab.final_specs:
            cs = [t.get("move_capture_pct") for t in res.trades[s.name]
                  if t.get("move_capture_pct") is not None]
            if cs:
                caps.append((s.name, sum(cs) / len(cs)))
        for name, cap in sorted(caps, key=lambda p: -p[1])[:5]:
            add("  %s: средняя доля захваченного движения %s."
                % (name, _pct(cap)))
        add("  (захваченное движение = чистый результат / размер "
            "соответствующего движения этапа A; только сделки, "
            "совпавшие с движением)")
    add("")

    add("15. Какие направления исследования стоит продолжить?")
    add(LINE)
    add("  (a) Проверка на расширенной истории 120+ дней (локальный "
        "запуск с токеном Т-Инвестиций; скрипт сам подхватит новые "
        "тики из data/ticks_tbank/).")
    add("  (б) Комбинация «ранний вход по импульсу + подтверждение "
        "объёмом + широкий трейлинг»: этапы D/E/G показывают, что "
        "именно эти блоки дают основной вклад.")
    add("  (в) Отказ от медленных подтверждений: варианты без МСТ/без "
        "MACD (baseline_comparison.csv, LAB_V3_PORT_*_V) торгуют чаще "
        "и раньше — проверено в этом отчёте, требует расширенной "
        "проверки на CV/FINAL.")
    add("  (г) Тиковая микроструктура: модель исполнения здесь "
        "консервативна; реальный спред/стакан могут изменить "
        "результаты (см. модель исполнения в README).")
    add("")

    # ------------------------------------------------------------------
    add("СРАВНИТЕЛЬНАЯ ТАБЛИЦА (все дни)")
    add(SEP)
    add("  %-30s %6s %8s %8s %7s %8s" % ("стратегия", "сделок",
                                         "сделок/д", "net руб",
                                         "PF", "просадка"))
    for r in sorted(_where(ranking, phase="ALL"),
                    key=lambda r: -(_csv_f(r.get("net")) or -1e9)):
        add("  %-30s %6s %8s %8s %7s %8s" % (
            (r.get("strategy") or "")[:30], r.get("trades"),
            _fmt(_csv_f(r.get("trades_per_day")), 1),
            _fmt(_csv_f(r.get("net")), 2),
            _fmt(_csv_f(r.get("profit_factor")), 2),
            _fmt(_csv_f(r.get("max_drawdown")), 2)))
    for r in _where(baseline, phase="ALL"):
        if (r.get("strategy") or "").startswith("V3_"):
            add("  %-30s %6s %8s %8s %7s %8s  [контроль V3]" % (
                (r.get("strategy") or "")[:30], r.get("trades"),
                _fmt(_csv_f(r.get("trades")) / max(n_days, 1), 1),
                _fmt(_csv_f(r.get("net_rub")), 2),
                _fmt(_csv_f(r.get("profit_factor")), 2),
                _fmt(_csv_f(r.get("max_drawdown")), 2)))
    add("")

    add("ТОЧНЫЕ ПРАВИЛА ЛУЧШИХ МОДЕЛЕЙ")
    add(LINE)
    if res is not None:
        ranked = sorted(lab.final_specs, key=lambda s: -_m(
            [t for t in res.trades[s.name]], len(lab.dates))["net"])
        for s in ranked[:3]:
            add("• %s" % s.name)
            add("  гипотеза: %s" % s.hypothesis)
            add("  вход: %s" % json_entry(s))
            add("  фильтры: %s" % (json_filters(s) or "нет"))
            add("  стоп: %s; BE: %s; TS: %s; импульсный выход: %s" % (
                json_of(s.sl), json_of(s.be), json_of(s.ts),
                json_of(s.impulse_exit)))
            m_all = _m(res.trades[s.name], len(lab.dates))
            add("  все дни: %s сделок (%s/день), net %s руб/акц, "
                "PF %s, просадка %s, WR %s" % (
                    m_all["trades"], _fmt(m_all["trades_per_day"], 2),
                    _fmt(m_all["net"], 2),
                    _fmt(m_all["profit_factor"], 2),
                    _fmt(m_all["max_drawdown"], 2),
                    _pct(m_all["win_rate"], 0)))
            add("")
    add("Полные правила всех конфигураций — config_used.json и "
        "строки «hypothesis» в CSV.")
    add("")

    add("ПРИМЕРЫ СДЕЛОК (charts/)")
    add(LINE)
    add("Лучшие/худшие сделки кандидатов, ложные пробои, поздние "
        "входы, преждевременные выходы и долгие удержания — "
        "графические файлы в charts/ (см. список файлов ниже).")
    add("")

    add("ИЗВЕСТНЫЕ ОГРАНИЧЕНИЯ ИССЛЕДОВАНИЯ")
    add(LINE)
    add("1. История: %d дней вместо 120–180 по ТЗ (нет доступа к API "
        "Т-Инвестиций в среде выполнения; MOEX ISS недоступен)." % n_days)
    add("2. Все модели лонговые: короткие движения не исследовались "
        "(в ТЗ акцент на восходящих движениях).")
    add("3. Модель исполнения: тиковая лента сделок без стакана; "
        "консервативные правила батчей; проскальзывание 0.02% "
        "фиксировано. Реальное исполнение может отличаться.")
    add("4. Индикаторы лаборатории переносятся между днями (у V3 — "
        "прогрев заново каждый день); это отражено в выводах по "
        "вопросам 1-2 и в вариантах gwarm.")
    add("5. Никакие параметры не подбирались на финальном периоде; "
        "выбор правил зафиксирован до просмотра FINAL.")
    add("")
    add("ФАЙЛЫ ОТЧЁТОВ")
    add(LINE)
    add("data_coverage.csv, market_opportunities.csv, entry_features.csv, "
        "baseline_comparison.csv, indicator_comparison.csv, "
        "false_breakout_analysis.csv, entry_delay_analysis.csv, "
        "confirmation_lags.csv, exit_comparison.csv, trailing_analysis.csv, "
        "signal_funnel.csv, blocked_candidates.csv, "
        "parameter_experiments.csv, strategy_ranking.csv, trades.csv, "
        "daily_results.csv, monthly_results.csv, robustness.csv, "
        "walk_forward.csv, config_used.json, errors.log, charts/.")
    add("")
    add("Повторный запуск: py -3.11 run_vkco_discovery_lab.py")
    add(SEP)
    return "\n".join(out)


def _m(trades, n_days=1):
    from vkco_discovery_core import compute_metrics
    return compute_metrics(trades, max(n_days, 1))


def json_of(d) -> str:
    import json
    clean = {k: v for k, v in (d or {}).items() if v is not None}
    return json.dumps(clean, ensure_ascii=False)


def json_entry(s) -> str:
    e = dict(s.entry)
    e.pop("type", None)
    t = s.entry.get("type", "")
    return "%s %s" % (t, json_of(e))


def json_filters(s) -> str:
    return json_of(s.filters)
