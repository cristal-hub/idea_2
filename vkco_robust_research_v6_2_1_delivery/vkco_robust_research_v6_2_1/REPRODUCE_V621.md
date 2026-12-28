# Инструкция воспроизведения V6.2.1

## Требования
- Python 3.12, numpy, pandas, pytest (см. requirements.txt в корне репо).
- Данные: data/ticks_tbank/*.csv (36 файлов HEAD + 59 восстановленных из git-истории
  def02e9) и data/candles/*.csv (90 файлов, 6 в HEAD + 84 из def02e9).
  Восстановление: `git show def02e9:data/candles/<file> > data/candles/<file>` (и так же для тиков).
  Контрольные суммы всех входных файлов: manifests/run_manifest_v621.json (data_sha256).
- Репозиторий в состоянии коммита fa7608f91bfa58e425bbd6f6269f8c94017594f8.

## Порядок запуска (из корня репозитория)
1. Тесты движка:
   python3 -m pytest vkco_robust_research_v6_2_1/tests/test_v621.py -q
   python3 -m pytest vkco_robust_research_v6_2_1/tests/test_v62.py -q
2. Полный конвейер (каждая стадия перезапускаема, пишет в vkco_robust_research_v6_2_1/results):
   python3 vkco_robust_research_v6_2_1/run_research_v62.py freeze
   python3 vkco_robust_research_v6_2_1/run_research_v62.py modeB
   python3 vkco_robust_research_v6_2_1/run_research_v62.py modeA
   python3 vkco_robust_research_v6_2_1/run_research_v62.py audit
   python3 vkco_robust_research_v6_2_1/run_research_v62.py mfe
   python3 vkco_robust_research_v6_2_1/run_research_v62.py wf
   python3 vkco_robust_research_v6_2_1/run_research_v62.py cost
   python3 vkco_robust_research_v6_2_1/run_research_v62.py sens
   python3 vkco_robust_research_v6_2_1/run_research_v62.py conc
   python3 vkco_robust_research_v6_2_1/run_research_v62.py regime
   python3 vkco_robust_research_v6_2_1/run_research_v62.py charts
3. Манифест и поставка:
   python3 vkco_robust_research_v6_2_1/engine/build_manifest_v621.py
   python3 vkco_robust_research_v6_2_1/engine/build_v621_report.py

## Чекпоинты
- Chunked-раннер: python3 vkco_robust_research_v6_2_1/engine/run_remaining.py --budget 540
  (свои каталоги engine/chunks/ и engine/checkpoints.jsonl внутри v6_2_1 — версии не смешиваются).
- Результаты V6.2 при повторном запуске НЕ читаются как «уже посчитанные»:
  каталог results/ у V6.2.1 отдельный и изначально пуст.

## Контрольные равенства (обязательные)
- cost exact 1.0x == Mode B той же конфигурации (иначе RuntimeError с диагностикой).
- центральный вариант sensitivity == Mode B (иначе RuntimeError).
- кэш-агрегация run_tasks/run_mode_b_parallel == последовательному сбору (тесты).
