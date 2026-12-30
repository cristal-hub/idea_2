# LAUNCH_POWERSHELL.md — запуск исследования V9 на Windows (Python 3.11)

Все команды выполняются из КОРНЯ репозитория (каталога, где лежат `data/`,
`vkco_baseline_restore/`, `vkco_causal_impulse_research_v9/`). Git не нужен.

```powershell
# 0) Предварительная проверка (состав данных, прогрев, отпечаток движка)
python vkco_causal_impulse_research_v9\scripts\s01_preflight.py

# 1) Полное исследование последовательно (все этапы; чанки возобновляемы)
python vkco_causal_impulse_research_v9\scripts\run_all.py

# 2) Продолжение после остановки — та же команда (готовые чанки пропускаются)
python vkco_causal_impulse_research_v9\scripts\run_all.py

# 3) Повторная генерация отчётов/графиков/реестра без пересчёта
python vkco_causal_impulse_research_v9\scripts\s14_charts_registry.py
python vkco_causal_impulse_research_v9\scripts\s15_reports.py

# 4) Проверка результатов (сверка эталона окна + тесты причинности)
python vkco_causal_impulse_research_v9\scripts\s02_baseline_w.py
python vkco_causal_impulse_research_v9\scripts\s03_causality.py
Get-Content vkco_causal_impulse_research_v9\verification\baseline_reconciliation.csv

# 5) Упаковка ZIP + SHA256-манифест
python vkco_causal_impulse_research_v9\scripts\s16_package.py
Get-FileHash vkco_causal_impulse_research_v9\manifest\MANIFEST.sha256 -Algorithm SHA256

# Журнал выполнения:
Get-Content vkco_causal_impulse_research_v9\logs\v9_run.log -Tail 50
```

Требования: Python 3.11, `numpy`, `pandas`, `matplotlib`
(`pip install numpy pandas matplotlib`). Никаких торговых API; только
локальные файлы `data/` репозитория. Движок и данные не изменяются.
