# VKCO Robust Research V6.2.2 — Independent Verification & Audit Closure

База: V6.2.1 (layout `vkco_robust_research_v6_2_1_delivery/vkco_robust_research_v6_2_1/`, коммит `4235b6e`). Только историческое моделирование на данных VKCO, виртуальные сделки, никаких реальных заявок. Параметры стратегий строго исходные (без ре-оптимизации).

## Что делает V6.2.2

1. **§3 пути** — корень репозитория определяется проходом вверх от `engine/` до каталога с `data/ticks_tbank` (работает на ЛЮБОЙ глубине вложенности, включая delivery-layout); явная передача пути: `VKCO_REPO_ROOT` / `VKCO_DATA_ROOT` (env) или `data_io.set_data_root(path)`.
2. **§4 независимое воспроизведение** — полный перезапуск 81 торгового дня; приоритетные конфигурации F4/BST, F4/BST_ATR, F5/FIX08; побитовая сверка каждой сделки с V6.2.1 → `results/reconciliation/trade_reconciliation.csv`.
3. **§5 причинность** — инвариант-аудит всех сделок + отчёт по неоднозначным пакетам тиков (одинаковый timestamp; в файлах НЕТ sequence ID — порядок строк не гарантирует биржевой порядок) → `results/audit/`.
4. **§6 permutation sensitivity** — полный пересчёт на исправленном движке: перестановки только внутри пакетов одинаковых timestamp, фиксированные seed (`base`, `reversed`, `rand1..rand20`) → `results/permutation/permutation_{runs,summary}.csv`.
5. **§7 exit research** — все варианты выхода на ОДИНАКОВОМ наборе входов (замороженный поток сигналов), MFE/MAE/захват/отдача, удержание импульсов 3–4% → `results/exit_research/`.
6. **§8 концентрация** → `results/concentration/profit_concentration.csv` (+ по месяцам и по walk-forward периодам).
7. **§9 издержки** — точные прогоны 1.0×/1.5×/2.0× (1.0× = обязательный контроль == Mode B) + раздельно комиссия/проскальзывание → `results/cost_stress/cost_stress.csv`.
8. **§10 F5 FIX08** — перерасчёт нетто независимо от сырых цен, причинность, концентрация, устойчивость по периодам, достаточность выборки (Wilson CI, bootstrap) → `results/f5_check/`.
9. **§11 вердикты** PASS/CONDITIONAL/FAIL → `AUDIT_V6_2_2.md`.
10. **§12 walk-forward** — полный пересчёт 3 фолдов × 9 пар (семейство, стоп) → `results/walk_forward/walk_forward_{picks,chained}.csv`.

## Команды запуска (из любого каталога)

```bash
# тесты (52): пути §3 + регрессия V6.2.1 + движок
python3 -m pytest vkco_robust_research_v6_2_2/tests/test_v622.py -q
python3 -m pytest vkco_robust_research_v6_2_2/tests/test_v621.py -q
python3 -m pytest vkco_robust_research_v6_2_2/tests/test_v62.py -q

# конвейер (каждая стадия — отдельный процесс, результаты в vkco_robust_research_v6_2_2/results)
python3 vkco_robust_research_v6_2_2/engine/stages_core.py freeze      # §4: заморозка сигналов
python3 vkco_robust_research_v6_2_2/engine/v622_priority_modeb.py     # §4: Mode B приоритетных конфигураций
python3 vkco_robust_research_v6_2_2/engine/stages_core.py modeA       # §7: одинаковые входы × все выходы
python3 vkco_robust_research_v6_2_2/engine/v622_reconcile.py          # §4: сверка сделок с V6.2.1
python3 vkco_robust_research_v6_2_2/engine/stages_audit.py            # §5: инварианты + неоднозначные пакеты
python3 vkco_robust_research_v6_2_2/engine/v622_perm_sensitivity.py   # §6: перестановки тиков (fixed seeds)
python3 vkco_robust_research_v6_2_2/engine/stages_robust.py wf        # §8/§12: walk-forward
python3 vkco_robust_research_v6_2_2/engine/v622_cost_stress.py        # §9: 1.0/1.5/2.0 + декомпозиция
python3 vkco_robust_research_v6_2_2/engine/v622_exit_research.py      # §7: таблицы выходов
python3 vkco_robust_research_v6_2_2/engine/v622_concentration.py      # §8: концентрация
python3 vkco_robust_research_v6_2_2/engine/v622_f5_check.py           # §10: F5 FIX08
python3 vkco_robust_research_v6_2_2/engine/build_manifest_v622.py     # §12: SHA256-манифест
python3 vkco_robust_research_v6_2_2/engine/v622_audit_report.py       # §11: AUDIT_V6_2_2.md + ZIP

# явный путь к данным (если данные вне дерева репозитория)
VKCO_REPO_ROOT=/path/to/repo python3 vkco_robust_research_v6_2_2/engine/stages_core.py freeze
```

## Данные

Тики `data/ticks_tbank/`, свечи `data/candles/`, логи загрузок `data/download_logs/` — те же файлы, что использовали V6.2/V6.2.1; SHA256 каждого файла в `manifests/manifest_v622.json`. 81 торговый день 2026-08-24..2026-12-25 (восстановление датасета из git-истории `def02e9` задокументировано в V6.2/V6.2.1 и сохранено здесь).
