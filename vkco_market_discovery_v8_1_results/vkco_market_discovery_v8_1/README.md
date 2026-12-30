# VKCO Market Discovery V8.1

## Исправления V8
1. First-touch labeling (AUD-001): v8_1_labels.py — сканирование баров
2. Metrics (AUD-002): v8_1_metrics.py — правильные precision/recall/F1/FPR
3. Обе модели (AUD-003): LogReg + HistGB реализованы
4. Block bootstrap (AUD-004): day-level, seed=42
5. Purge/embargo (AUD-005): наблюдения на границе split удаляются
6. Lift criterion (AUD-006): оценкa по CI + F1 + Brier, не только lift>=2

## Запуск
```bash
# тесты (18)
python3 -m pytest vkco_market_discovery_v8_1/tests/test_v8_1.py -q
# relabel + train (требуется ~90 мин)
python3 vkco_market_discovery_v8_1/v8_1_run.py
# только модели (датасет уже relabeled)
python3 vkco_market_discovery_v8_1/v8_1_models_only.py
```
