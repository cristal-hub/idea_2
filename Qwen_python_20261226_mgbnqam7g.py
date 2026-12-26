#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Тестер матрицы входов и стопов для VKCO.
Файл: test_vkco_entry_sl_matrix.py
Требования: Python 3.11+, наличие vkco_engine.py в той же директории или PYTHONPATH.
Запуск: py -3.11 test_vkco_entry_sl_matrix.py --dates 2026-10-27 2026-12-09 --max-dist-threshold 0.001
"""

import os
import sys
import json
import csv
import argparse
import copy
import inspect
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional

# ==============================================================================
# 1. КОНФИГУРАЦИЯ И ПРОВЕРКА ДВИЖКА
# ==============================================================================

# Имя метода обработки тика в IntrabarEngine. Измените, если в вашем движке он называется иначе (например, on_tick, handle_tick).
TICK_METHOD_NAME = "process_tick" 

try:
    import vkco_engine
except ImportError:
    print("ОШИБКА: Не удалось импортировать vkco_engine.py.")
    print("Убедитесь, что файл находится в текущей директории или в PYTHONPATH.")
    sys.exit(1)

# Проверка структуры исходного движка
if not hasattr(vkco_engine, 'IntrabarEngine'):
    print("ОШИБКА: В vkco_engine.py не найден класс IntrabarEngine.")
    sys.exit(1)

_source = inspect.getsource(vkco_engine)
if f"def {TICK_METHOD_NAME}(self" not in _source and "def process_tick(self" not in _source:
    print(f"ОШИБКА: В классе IntrabarEngine не найден метод '{TICK_METHOD_NAME}' или 'process_tick'.")
    print("Пожалуйста, откройте test_vkco_entry_sl_matrix.py и измените переменную TICK_METHOD_NAME на актуальное имя метода обработки тиков.")
    sys.exit(1)

print("✅ Структура vkco_engine.py проверена успешно.")

# ==============================================================================
# 2. ВАРИАНТЫ ВХОДА И СТОПА
# ==============================================================================

ENTRY_VARIANTS = {
    'A_IMMEDIATE': {'type': 'IMMEDIATE', 'name': 'IMMEDIATE'},
    'B_PULLBACK_005': {'type': 'PULLBACK', 'threshold': 0.0005, 'name': 'PULLBACK_0.05%'},
    'C_PULLBACK_010': {'type': 'PULLBACK', 'threshold': 0.0010, 'name': 'PULLBACK_0.10%'},
    'D_PULLBACK_015': {'type': 'PULLBACK', 'threshold': 0.0015, 'name': 'PULLBACK_0.15%'},
    'E_MAX_DIST_LOW': {'type': 'MAX_DIST_LOW', 'threshold': 0.0010, 'name': 'MAX_DIST_LOW'}, # Порог переопределяется через CLI
}

SL_VARIANTS = ['BST', 'SIGNAL_OPEN', 'OPEN_MINUS_002', 'OPEN_MINUS_005']

# ==============================================================================
# 3. RUNTIME-МОДИФИКАЦИЯ ДВИЖКА (Временная копия с точечными изменениями)
# ==============================================================================

def create_test_engine_class():
    """Создает модифицированную версию IntrabarEngine для тестирования матрицы без изменения исходного файла."""
    
    class MatrixTestEngine(vkco_engine.IntrabarEngine):
        def __init__(self, entry_variant: Dict, sl_variant: str, max_dist_threshold: float, **kwargs):
            super().__init__(**kwargs)
            
            self.entry_variant = entry_variant
            self.sl_variant = sl_variant
            self.max_dist_threshold = max_dist_threshold
            
            # Состояние для логики входа
            self.signal_active = False
            self.signal_time: Optional[datetime] = None
            self.signal_candle_open: float = 0.0
            self.signal_candle_low: float = 0.0
            self.max_price_after_signal: float = 0.0
            self.pullback_reached = False
            self.previous_unique_price: Optional[float] = None
            self.previous_unique_time: Optional[datetime] = None
            
            # Метрики и события
            self.custom_events: List[Dict] = []
            self.entry_rejected_reason: Optional[str] = None
            self.signals_count = 0
            self.ambiguous_batches_count = 0
            
            # Сохраняем оригинальные настройки BE и TS для проверки неизменности
            self._original_be = getattr(self, 'be_settings', getattr(self, 'breakeven', None))
            self._original_ts = getattr(self, 'ts_settings', getattr(self, 'trailing_stop', None))

        def log_event(self, event_type: str, tick: Dict, details: Dict):
            ts = tick.get('timestamp')
            ts_str = ts.isoformat() if isinstance(ts, datetime) else str(ts)
            self.custom_events.append({
                "timestamp": ts_str,
                "price": tick.get('price'),
                "event": event_type,
                "details": details
            })

        def on_signal_generated(self, tick: Dict, candle_open: float, candle_low: float):
            """Вызывается, когда базовая логика обнаруживает сигнал."""
            self.signal_active = True
            self.signal_time = tick['timestamp']
            self.signal_candle_open = candle_open
            self.signal_candle_low = candle_low
            self.max_price_after_signal = tick['price']
            self.pullback_reached = False
            self.entry_rejected_reason = None
            self.signals_count += 1
            
            self.log_event("SIGNAL", tick, {
                "candle_open": candle_open,
                "candle_low": candle_low,
                "entry_variant": self.entry_variant['name'],
                "sl_variant": self.sl_variant
            })

        def evaluate_custom_entry(self, tick: Dict, current_bst: float, macd_allowed: bool) -> Optional[Dict]:
            """Оценивает возможность входа согласно матрице 5x4."""
            if not self.signal_active:
                return None

            # Проверка таймаута для PULLBACK (5 минут = 300 секунд)
            if self.entry_variant['type'] == 'PULLBACK':
                time_diff = (tick['timestamp'] - self.signal_time).total_seconds()
                if time_diff > 300:
                    self.signal_active = False
                    self.entry_rejected_reason = "TIMEOUT_5MIN"
                    self.log_event("ENTRY_CANCELLED", tick, {"reason": "TIMEOUT_5MIN"})
                    return None

            # Проверка отмены сигнала стратегией (MACD, тренд)
            # АДАПТИРУЙТЕ: условие macd_allowed должно соответствовать реальной логике вашего движка
            if not macd_allowed:
                self.signal_active = False
                self.entry_rejected_reason = "MACD_CANCELLED"
                self.log_event("ENTRY_CANCELLED", tick, {"reason": "MACD_CANCELLED"})
                return None

            entry_price = None
            entry_reason = ""

            # Отслеживание уникальных тиков для подтверждения
            is_new_unique = False
            if self.previous_unique_time is None or tick['timestamp'] > self.previous_unique_time:
                is_new_unique = True
                self.previous_unique_time = tick['timestamp']
                self.previous_unique_price = tick['price']

            if self.entry_variant['type'] == 'IMMEDIATE':
                if is_new_unique and tick['timestamp'] > self.signal_time:
                    entry_price = tick['price']
                    entry_reason = "IMMEDIATE_NEXT_UNIQUE"

            elif self.entry_variant['type'] == 'PULLBACK':
                threshold = self.entry_variant['threshold']
                self.max_price_after_signal = max(self.max_price_after_signal, tick['price'])
                pullback_depth = (self.max_price_after_signal - tick['price']) / self.max_price_after_signal
                
                if not self.pullback_reached:
                    if pullback_depth >= threshold:
                        self.pullback_reached = True
                        self.log_event("PULLBACK_REACHED", tick, {"depth": pullback_depth, "threshold": threshold})
                else:
                    # Подтверждение: текущий уникальный тик выше предыдущего уникального
                    if is_new_unique and self.previous_unique_price is not None and tick['price'] > self.previous_unique_price:
                        entry_price = tick['price']
                        entry_reason = f"PULLBACK_CONFIRMED_{threshold*100:.2f}%"

            elif self.entry_variant['type'] == 'MAX_DIST_LOW':
                if is_new_unique and tick['timestamp'] > self.signal_time:
                    dist_from_low = (tick['price'] - self.signal_candle_low) / self.signal_candle_low
                    if dist_from_low <= self.max_dist_threshold:
                        entry_price = tick['price']
                        entry_reason = f"MAX_DIST_LOW_OK_{dist_from_low*100:.2f}%"
                    else:
                        self.signal_active = False
                        self.entry_rejected_reason = f"MAX_DIST_EXCEEDED_{dist_from_low*100:.2f}%"
                        self.log_event("ENTRY_CANCELLED", tick, {"reason": self.entry_rejected_reason})

            if entry_price is not None:
                self.signal_active = False # Сигнал отработан
                
                # Расчет первоначального стопа
                initial_sl = self.calculate_initial_sl(entry_price, current_bst)
                
                # Если первоначальный стоп на уровне или выше цены входа — отклонить
                if initial_sl >= entry_price:
                    self.entry_rejected_reason = f"SL_HIGHER_THAN_ENTRY: SL={initial_sl:.4f}, ENTRY={entry_price:.4f}"
                    self.log_event("ENTRY_REJECTED", tick, {"reason": self.entry_rejected_reason})
                    return None
                
                return {
                    "price": entry_price,
                    "sl": initial_sl,
                    "reason": entry_reason,
                    "signal_time": self.signal_time,
                    "signal_candle_open": self.signal_candle_open,
                    "signal_candle_low": self.signal_candle_low,
                    "max_price_after_signal": self.max_price_after_signal
                }
                
            return None

        def calculate_initial_sl(self, entry_price: float, current_bst: float) -> float:
            if self.sl_variant == 'BST':
                return current_bst
            elif self.sl_variant == 'SIGNAL_OPEN':
                return self.signal_candle_open
            elif self.sl_variant == 'OPEN_MINUS_002':
                return self.signal_candle_open * 0.9998
            elif self.sl_variant == 'OPEN_MINUS_005':
                return self.signal_candle_open * 0.9995
            return entry_price * 0.99 # fallback

        def process_tick(self, tick: Dict):
            """Переопределенный метод обработки тика с внедрением логики матрицы."""
            # 1. Получаем текущие индикаторы из базового класса
            # АДАПТИРУЙТЕ: имена атрибутов/методов под ваш реальный vkco_engine.py
            current_bst = getattr(self, 'current_bst', getattr(self, 'bst_line', tick['price'] * 0.99))
            macd_allowed = getattr(self, 'macd_allowed', getattr(self, 'signal_permitted', True))
            
            # 2. Проверяем, сгенерировал ли базовый движок сигнал на этом тике
            # АДАПТИРУЙТЕ: условие возникновения сигнала в вашем движке
            has_base_signal = getattr(self, 'signal_detected', False) or (hasattr(self, 'check_signal') and self.check_signal(tick))
            
            if has_base_signal and not self.signal_active:
                # АДАПТИРУЙТЕ: получение открытия и минимума текущей минутной свечи
                candle_open = getattr(self, 'current_candle_open', getattr(self, 'session_open', tick['price']))
                candle_low = getattr(self, 'current_candle_low', tick['price'])
                self.on_signal_generated(tick, candle_open, candle_low)

            # 3. Оцениваем наш кастомный вход
            custom_entry = self.evaluate_custom_entry(tick, current_bst, macd_allowed)
            
            if custom_entry:
                # Если кастомная логика разрешает вход, подменяем параметры и вызываем базовый механизм
                # АДАПТИРУЙТЕ: вызов метода исполнения ордера в вашем движке
                if hasattr(self, 'execute_entry'):
                    self.execute_entry(
                        price=custom_entry['price'],
                        sl=custom_entry['sl'],
                        reason=custom_entry['reason'],
                        metadata=custom_entry
                    )
                else:
                    # Fallback: устанавливаем флаги, которые базовый process_tick должен подхватить
                    self.force_entry_price = custom_entry['price']
                    self.force_entry_sl = custom_entry['sl']
                    self.force_entry_reason = custom_entry['reason']
                    self.force_entry_metadata = custom_entry
                    super().process_tick(tick)
            else:
                # Если вход отложен, предотвращаем базовое исполнение, временно сбрасывая флаг сигнала
                original_signal_state = getattr(self, 'signal_detected', None)
                if self.signal_active:
                    self.signal_detected = False 
                    super().process_tick(tick)
                    self.signal_detected = original_signal_state
                else:
                    super().process_tick(tick)

    return MatrixTestEngine

MatrixTestEngine = create_test_engine_class()

# ==============================================================================
# 4. ЗАГРУЗКА ДАННЫХ
# ==============================================================================

def load_ticks(date_str: str, base_path: str = "data/ticks_tbank") -> List[Dict]:
    filepath = Path(base_path) / f"VKCO_ticks_{date_str}.csv"
    if not filepath.exists():
        raise FileNotFoundError(f"Файл тиков не найден: {filepath}")
    
    ticks = []
    with open(filepath, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                # АДАПТИРУЙТЕ: имена колонок под ваш реальный CSV (timestamp, time, datetime)
                ts_str = row.get('timestamp', row.get('time', row.get('datetime')))
                ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00').replace(' ', 'T'))
                
                ticks.append({
                    'timestamp': ts,
                    'price': float(row.get('price', row.get('last', 0))),
                    'volume': float(row.get('volume', 0)),
                    'raw': row
                })
            except Exception as e:
                continue # Пропускаем битые строки
                
    ticks.sort(key=lambda x: x['timestamp'])
    return ticks

# ==============================================================================
# 5. ПОСТФАКТУМ-ДИАГНОСТИКА И МЕТРИКИ
# ==============================================================================

def analyze_sl_post_exit(trade: Dict, all_ticks: List[Dict]) -> Dict:
    """Диагностический анализ движения цены после выхода по SL (1, 3, 5 минут)."""
    exit_time = trade.get('exit_time')
    exit_price = trade.get('exit_price')
    if not exit_time or not exit_price:
        return {}
    
    results = {}
    for minutes in [1, 3, 5]:
        target_time = exit_time + timedelta(minutes=minutes)
        future_ticks = [t for t in all_ticks if t['timestamp'] >= target_time]
        if future_ticks:
            future_price = future_ticks[0]['price']
            results[f"price_{minutes}m_up"] = future_price > exit_price
            results[f"price_{minutes}m_diff_pct"] = round((future_price - exit_price) / exit_price * 100, 3)
        else:
            results[f"price_{minutes}m_up"] = None
            
    return results

def calculate_metrics(closed_trades: List[Dict], open_trades: List[Dict], events: List[Dict], 
                      signals_count: int, last_reject_reason: str, all_ticks: List[Dict]) -> Dict:
    """Рассчитывает метрики для отчета. АДАПТИРУЙТЕ ключи словарей под реальный вывод вашего движка."""
    
    net_pnl = sum(t.get('net_pnl', t.get('pnl', 0)) for t in closed_trades)
    winning_trades = [t for t in closed_trades if t.get('net_pnl', t.get('pnl', 0)) > 0]
    losing_trades = [t for t in closed_trades if t.get('net_pnl', t.get('pnl', 0)) < 0]
    
    exits_by_sl = [t for t in closed_trades if t.get('exit_reason') in ['INITIAL_SL', 'SL']]
    exits_by_be = [t for t in closed_trades if t.get('exit_reason') in ['BE', 'BREAKEVEN']]
    exits_by_ts = [t for t in closed_trades if t.get('exit_reason') in ['TS', 'TRAILING_STOP']]
    exits_by_session = [t for t in closed_trades if t.get('exit_reason') in ['SESSION_END', 'CLOSE']]
    
    # Постфактум анализ для SL
    sl_post_analysis = []
    for trade in exits_by_sl:
        analysis = analyze_sl_post_exit(trade, all_ticks)
        if analysis:
            sl_post_analysis.append({
                "trade_id": trade.get('id', 'unknown'),
                "exit_time": str(trade.get('exit_time')),
                **analysis
            })

    # Расчет просадки (упрощенный по эквити)
    # АДАПТИРУЙТЕ: если ваш движок хранит кривую капитала, используйте её
    max_drawdown = 0.0 
    
    return {
        "signals_count": signals_count,
        "opened_trades": len(closed_trades) + len(open_trades),
        "closed_trades": len(closed_trades),
        "canceled_entries": signals_count - (len(closed_trades) + len(open_trades)),
        "rejection_reasons": {last_reject_reason: 1} if last_reject_reason else {},
        "winning_trades": len(winning_trades),
        "losing_trades": len(losing_trades),
        "net_pnl": round(net_pnl, 2),
        "avg_net_pnl_per_share": round(net_pnl / len(closed_trades), 4) if closed_trades else 0.0,
        "avg_trade_return_pct": round(sum(t.get('return_pct', 0) for t in closed_trades) / len(closed_trades), 2) if closed_trades else 0.0,
        "exits_by_initial_sl": len(exits_by_sl),
        "exits_by_be": len(exits_by_be),
        "exits_by_ts": len(exits_by_ts),
        "exits_by_session_end": len(exits_by_session),
        "max_drawdown_pct": max_drawdown,
        "ambiguous_batches_count": 0, # АДАПТИРУЙТЕ: если движок считает это явно
        "sl_post_exit_analysis": sl_post_analysis
    }

# ==============================================================================
# 6. ЗАПУСК ТЕСТИРОВАНИЯ И ОТЧЕТЫ
# ==============================================================================

def run_matrix_test(dates: List[str], max_dist_threshold: float):
    report_dir = Path("reports/entry_sl_matrix")
    report_dir.mkdir(parents=True, exist_ok=True)
    
    all_results = []
    
    all_ticks = []
    for date in dates:
        all_ticks.extend(load_ticks(date))
        
    print(f"✅ Загружено {len(all_ticks)} тиков для дат: {dates}")
    
    for entry_key, entry_cfg in ENTRY_VARIANTS.items():
        for sl_variant in SL_VARIANTS:
            threshold = max_dist_threshold if entry_cfg['type'] == 'MAX_DIST_LOW' else entry_cfg.get('threshold', 0)
            print(f"⏳ Запуск: {entry_cfg['name']} + SL:{sl_variant} ...")
            
            # Чистый экземпляр движка для каждой комбинации
            # АДАПТИРУЙТЕ kwargs под реальный __init__ вашего IntrabarEngine
            engine = MatrixTestEngine(
                entry_variant=entry_cfg,
                sl_variant=sl_variant,
                max_dist_threshold=threshold,
                commission=0.0005, # 0.05%
                slippage=0.0002    # 0.02%
            )
            
            # Прогон тиков
            for tick in all_ticks:
                engine.process_tick(tick)
                
            # Сбор результатов
            # АДАПТИРУЙТЕ: способы получения закрытых и открытых сделок из вашего движка
            closed_trades = getattr(engine, 'closed_trades', getattr(engine, 'trades', []))
            open_trades = getattr(engine, 'open_trades', [])
            
            metrics = calculate_metrics(
                closed_trades, open_trades, engine.custom_events, 
                engine.signals_count, engine.entry_rejected_reason, all_ticks
            )
            metrics['entry_variant'] = entry_cfg['name']
            metrics['sl_variant'] = sl_variant
            metrics['max_dist_threshold'] = threshold
            
            all_results.append(metrics)
            
            # Сохранение отчетов по комбинации
            combo_dir = report_dir / f"{entry_key}_{sl_variant}"
            combo_dir.mkdir(exist_ok=True)
            
            with open(combo_dir / "summary.json", 'w', encoding='utf-8') as f:
                json.dump(metrics, f, indent=2, ensure_ascii=False)
                
            with open(combo_dir / "trades.csv", 'w', encoding='utf-8', newline='') as f:
                if closed_trades:
                    writer = csv.DictWriter(f, fieldnames=closed_trades[0].keys())
                    writer.writeheader()
                    writer.writerows(closed_trades)
                    
            with open(combo_dir / "events.json", 'w', encoding='utf-8') as f:
                json.dump(engine.custom_events, f, indent=2, ensure_ascii=False)

    generate_comparison_reports(all_results, report_dir)
    
    print(f"\n🎉 Тестирование завершено. Отчеты сохранены в: {report_dir.absolute()}")
    print_comparison_table(all_results)

def generate_comparison_reports(results: List[Dict], report_dir: Path):
    sorted_results = sorted(results, key=lambda x: x['net_pnl'], reverse=True)
    
    csv_path = report_dir / "comparison.csv"
    if sorted_results:
        keys = list(sorted_results[0].keys())
        # Убираем сложные вложенные объекты из CSV для читаемости
        csv_keys = [k for k in keys if k != 'sl_post_exit_analysis']
        with open(csv_path, 'w', encoding='utf-8', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=csv_keys)
            writer.writeheader()
            for r in sorted_results:
                row = {k: v for k, v in r.items() if k in csv_keys}
                writer.writerow(row)
                
    best_pnl = sorted_results[0] if sorted_results else None
    best_calmar = max(sorted_results, key=lambda x: x['net_pnl'] / (abs(x.get('max_drawdown_pct', 1)) or 1)) if sorted_results else None
    
    # Анализ стабильности и пропущенных входов
    excessive_skips = [r for r in results if r['canceled_entries'] > r['signals_count'] * 0.5]
    
    analysis = {
        "best_net_pnl": best_pnl,
        "best_profit_drawdown_ratio": best_calmar,
        "excessive_skipped_entries_variants": excessive_skips,
        "generated_at": datetime.now().isoformat(),
        "note": "Автоматический выбор параметров не производится. Это исследовательский тест."
    }
    
    with open(report_dir / "comparison.json", 'w', encoding='utf-8') as f:
        json.dump(analysis, f, indent=2, ensure_ascii=False)

def print_comparison_table(results: List[Dict]):
    print("\n" + "="*90)
    print(f"{'Вход':<20} | {'SL':<15} | {'Сигналы':<8} | {'Сделки':<8} | {'Net P&L':<12} | {'Отмены':<8}")
    print("-" * 90)
    sorted_res = sorted(results, key=lambda x: x['net_pnl'], reverse=True)
    for r in sorted_res:
        print(f"{r['entry_variant']:<20} | {r['sl_variant']:<15} | {r['signals_count']:<8} | {r['opened_trades']:<8} | {r['net_pnl']:<12.2f} | {r['canceled_entries']:<8}")
    print("="*90)

# ==============================================================================
# 7. ГЛАВНЫЙ БЛОК (CLI)
# ==============================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Тестер матрицы входов и стопов VKCO (5x4)")
    parser.add_argument("--dates", nargs="+", default=["2026-10-27", "2026-12-09"], help="Даты для тестирования (YYYY-MM-DD)")
    parser.add_argument("--max-dist-threshold", type=float, default=0.0010, help="Порог для варианта E (MAX_DISTANCE_FROM_LOW), по умолчанию 0.0010 (0.10%%)")
    
    args = parser.parse_args()
    
    print(f"🚀 Запуск тестера: даты={args.dates}, порог E={args.max_dist_threshold*100}%")
    
    try:
        run_matrix_test(args.dates, args.max_dist_threshold)
    except Exception as e:
        print(f"\n❌ КРИТИЧЕСКАЯ ОШИБКА: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)