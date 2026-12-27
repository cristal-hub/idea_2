# Расхождения и особенности данных (этап 0)

Сгенерировано автоматически. Дни: все 8 аннотированных (10 движений M1-M10).

## Обнаруженные расхождения
- 2026-12-01: 3 candle gaps inside session, first 2026-12-01 18:54:00 -> 2026-12-01 18:57:00
- 2026-12-01: candle/tick mismatch hl=0 close=2 max_diff=0.0500 (minute candle source trades differ from tick tape tail; documented, not silently fixed)
- 2026-12-02: 2 candle gaps inside session, first 2026-12-02 07:50:00 -> 2026-12-02 07:52:00
- 2026-12-02: candle/tick mismatch hl=0 close=1 max_diff=0.0500 (minute candle source trades differ from tick tape tail; documented, not silently fixed)
- 2026-12-03: 3 candle gaps inside session, first 2026-12-03 18:54:00 -> 2026-12-03 18:57:00
- 2026-12-03: candle/tick mismatch hl=0 close=3 max_diff=0.2500 (minute candle source trades differ from tick tape tail; documented, not silently fixed)
- 2026-12-04: 11 candle gaps inside session, first 2026-12-04 12:52:00 -> 2026-12-04 12:54:00
- 2026-12-04: candle/tick mismatch hl=0 close=3 max_diff=0.2500 (minute candle source trades differ from tick tape tail; documented, not silently fixed)
- 2026-12-07: 2 candle gaps inside session, first 2026-12-07 07:49:00 -> 2026-12-07 07:51:00
- 2026-12-07: candle/tick mismatch hl=0 close=9 max_diff=0.2500 (minute candle source trades differ from tick tape tail; documented, not silently fixed)
- 2026-12-08: 2 candle gaps inside session, first 2026-12-08 18:54:00 -> 2026-12-08 18:57:00
- 2026-12-09: 3 candle gaps inside session, first 2026-12-09 18:54:00 -> 2026-12-09 18:57:00
- 2026-12-10: 9 candle gaps inside session, first 2026-12-10 09:46:00 -> 2026-12-10 09:48:00
- 2026-12-10: candle/tick mismatch hl=0 close=1 max_diff=0.0500 (minute candle source trades differ from tick tape tail; documented, not silently fixed)

## Систематические свойства данных (влияют на любую реконструкцию)

1. `TRADE_TS` в тиках — UTC (суффикс Z), терминал — МСК (UTC+3). Все времена в исследовании приведены к МСК.
2. Внутри одной секунды приходят десятки сделок с разными ценами; порядок внутри batch не гарантируется выгрузкой. V3 отбрасывает такие batch целиком (`ambiguous batch`), терминал — строит свечи из всех сделок. Это фундаментальное расхождение робота и терминала (подробно — indicator_parity_report.md).
3. Повторяющиеся строки (полностью идентичные сделки) сохранены: нет доказательств, что это технические дубли, а не реальные одновременные сделки.
4. Сырой порядок строк в тик-файлах не монотонен по времени — конвейер сортирует (stable sort) перед обработкой.