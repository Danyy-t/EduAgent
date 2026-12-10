# План и результаты тестирования

## Текущая автоматическая проверка

Полный suite после v0.3.3: **86 passed, 4 skipped, 0 failed, 5 SWIG/PyMuPDF warnings за 9.48 с**. Skip: тесты видео/PPTX-видео, требующие FFmpeg, недоступного в sandbox. Дополнительный targeted suite Material Analysis после изменения resume digest: **14 passed**. Существующие проверки AI foundation, extraction, document extraction, multimodal, grouping и recursive cache сохранены.

Sandbox smoke CLI: `eduagent analyze --help` и строгая проверка `configs/local.yaml` прошли. `ai doctor` прочитал локальные настройки, но loopback к Ollama отклонён Windows sandbox с `WinError 10013`. Структурно валидные mock/test responses подтверждают только кодовые контракты, не реальный инференс.

`uv lock --check --offline` не завершился в sandbox: uv получил Access denied при сохранении системного interpreter cache. Для проверки на пользовательской машине используйте команды README. Текущий v0.3.3 не менял список зависимостей.

## Material Analysis unit coverage

- Реальная строгая `configs/local.yaml`, один аналитический record и явная инициализация moderation/relations.
- Детерминированное content, OCR/ASR/tables/Vision reuse, дедупликация одинакового ASR/subtitle/OCR-visible text.
- Evidence source/artifact validation, происхождение и partial result при пропущенных блоках.
- Недостаточный input, invalid/truncated JSON, semantic warnings, lesson taxonomy.
- Большие материалы, chunking, aggregation, chunk cap и бюджет.
- Operation cache, cache hit без повторного вызова provider, content invalidation, force, resume, digest/model/prompt/config identity.
- JSON/JSONL/CSV UTF-8 export, защита от prompt injection.

Mock provider применяется только тестами. Рабочий `MaterialAnalysisAgent` создаёт существующий локальный provider через строгую config factory.

## Host acceptance с реальной Ollama

На Windows PowerShell, из корня проекта, при уже работающей Ollama и установленной модели:

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
uv lock --check --offline
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\generate_material_analysis_fixtures.py
.\.venv\Scripts\python.exe scripts\benchmark_material_analysis.py --config configs\local.yaml --enriched-dir tests\fixtures\material_analysis\enriched --expectations tests\fixtures\material_analysis\reference_expectations.json --output docs\demo_material_analysis\benchmark_host_v033.json --budget-seconds 3600
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp-v033-host
```

Для полной offline-приёмки отключить внешний интернет до `ai doctor`; сохранить benchmark в отдельный новый файл. Benchmark дважды обрабатывает один acceptance set: forced inference (не утверждает холодную загрузку модели) и кэшированный повтор. Проверьте actual response JSON и per-material runs; валидность схемы не подменяет ручную проверку смысла.

Измерить actual runtime на целевом компьютере. В host run проверить, что subject и topic различены в 5 синтетических предметных кейсах, длинный материал имеет корректную coverage/partial, insufficient материал не вызывает модель, invalid evidence отсутствует, cache replay не совершает повторных вызовов.

## Предыдущая v0.3.2 host приёмка

Пользователь подтвердил 77 passed, 0 failed, 0 skipped и 5 warnings. ASR reference: 19.272 с, 6.00617 с processing, WER 0.285714, CER 0.032967. Benchmark v2: 11/11 success; repeat 32 cache hits / 0 misses. Полная таблица — в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).
