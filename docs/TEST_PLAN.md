# План и результаты тестирования

## Текущие regression проверки v0.3.3

После исправления coverage/provenance/status: `tests/test_material_analysis.py` — **25 passed**; `tests/test_analysis_benchmark.py` — **2 passed**. Полный suite: **100 passed, 4 skipped, 0 failed, 5 warnings за 10.37 с**; 4 пропуска относятся к FFmpeg/PPTX-видео, которые sandbox не обнаруживает. При завершении интерпретатора после pytest summary дополнительно напечатан SWIG `swigvarlink` warning. Проверены: 1/1, 2/2 и 6/26 coverage; нулевое покрытие, недостаточный контент, ошибка chunk и истёкший бюджет; детерминированный stratified selection; неоднозначные источники; evidence merge без потери повторного content; несовпадение source/artifact и locator; незакрытое мультимедийное обогащение; cache replay без изменения статуса; aggregation failure с сохранением частичных ответов.

Локальная sandbox не подтверждает реальный Ollama запрос; ранее пользователь подтвердил offline host inference. Фактический сохранённый benchmark v1 содержит известную ошибку отображения chunk coverage. Сохранённые исторические артефакты не перезаписывались. Новый benchmark v2 поддерживает `--case` для выборочного прогона и раздельно выводит reference integrity, полноту, cache usage и subject/topic метрики.

## Material Analysis unit coverage

- Реальная строгая `configs/local.yaml`, один аналитический record и явная инициализация moderation/relations.
- Детерминированное content, OCR/ASR/tables/Vision reuse, дедупликация одинакового ASR/subtitle/OCR-visible text.
- Evidence source/artifact ownership и locator validation, неоднозначное provenance, сохранение всех evidence при дедупликации, partial result при неполном входе.
- Недостаточный input, invalid/truncated JSON, semantic warnings, lesson taxonomy.
- Большие материалы, детерминированный stratified chunk selection, counters/coverage by chunks and chars, aggregation fallback, chunk cap и бюджет.
- Operation cache, cache hit без повторного вызова provider, content invalidation, force, resume, digest/model/prompt/config identity.
- JSON/JSONL/CSV UTF-8 export, защита от prompt injection.

Mock provider применяется только тестами. Рабочий `MaterialAnalysisAgent` создаёт существующий локальный provider через строгую config factory.

## Краткая повторная host acceptance с реальной Ollama

На Windows PowerShell, из корня проекта, при уже работающей Ollama и установленной модели:

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\benchmark_material_analysis.py --config configs\local.yaml --enriched-dir tests\fixtures\material_analysis\enriched --expectations tests\fixtures\material_analysis\reference_expectations.json --case accept-ml-regression --case 38528353d0564e68e493 --case accept-long-ecology --output docs\demo_material_analysis\benchmark_host_v033_v2.json --budget-seconds 900
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp-v033-host
```

Перед запуском физически отключить внешний интернет. Новый benchmark дважды обрабатывает только три выбранных материала: forced inference и cache replay; он сохраняет отчёт и артефакты под новым именем, не трогая исторические файлы. Сравнить ecology coverage 6/26, обе subject/topic ошибки, statuses, calls/hits и полные actual JSON responses. Валидность схемы не подменяет ручную проверку смысла. `ai doctor --test-request` отправляет короткий инфраструктурный запрос, а не учебные материалы.

Измерить actual runtime на целевом компьютере. В host run проверить, что subject и topic различены в 5 синтетических предметных кейсах, длинный материал имеет корректную coverage/partial, insufficient материал не вызывает модель, invalid evidence отсутствует, cache replay не совершает повторных вызовов.

## Предыдущая v0.3.2 host приёмка

Пользователь подтвердил 77 passed, 0 failed, 0 skipped и 5 warnings. ASR reference: 19.272 с, 6.00617 с processing, WER 0.285714, CER 0.032967. Benchmark v2: 11/11 success; repeat 32 cache hits / 0 misses. Полная таблица — в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).
