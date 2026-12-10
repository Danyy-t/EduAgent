# EduAgent — состояние разработки

Обновлено: 2026-12-11. **Принятый этап: v0.3.1 Local AI Integration. Текущий этап: v0.3.2 Multimodal Understanding, реализация готова к проверке на целевом Windows host.**

## Актуальное состояние

### v0.3.1 Local AI Integration — принято пользователем

- Пользовательский офлайн-прогон: 61 passed, 0 failed, 0 skipped, 5 предупреждений SWIG/PyMuPDF, 5.16 с.
- Ollama 0.40.21 и `qwen3.5:4b` проверены пользователем: русскоязычный текстовый запрос, структурированный JSON, локальный Vision, cache hit без повторного вызова и корректный partial на лимите генерации.
- Пользовательский benchmark v2: 46.484 с. Фактический результат [benchmark_v2.json](demo_local_ai/benchmark_v2.json), SHA-256 `4C93F042C54F211639836E732D0A1091AA804DFED2A8314033FD8F3B928E6333`. Этот принятый результат сохранён без изменений.

### v0.3.2 Multimodal Understanding — реализовано, host inference не подтверждён

- Добавлены типизированные результаты OCR, ASR, Vision и EnrichedMaterial; обогащение сохраняет исходный envelope и происхождение source/root/parent/artifact, страницу, frame и временные отметки.
- Добавлен Tesseract адаптер: локальный executable, проверка `rus`/`eng` traineddata, TSV-блоки и координаты, confidence, Pillow preprocessing, размер/таймаут, атомарное кэширование.
- Добавлен Faster Whisper адаптер: только CPU/int8, исключительно локальный каталог модели, `local_files_only=True`, проверка `config.json` и `model.bin`, временные метки слов, overlap merge, worker timeout/terminate; автоматической загрузки модели нет.
- Vision использует локальный Ollama provider, существующий структурированный JSON контракт и AI cache; исходники не перезаписываются. Проверяется хеш, формат, размеры и лимиты кадров/объектов. Кэшируемая операция сохраняет provenance.
- Оркестратор применяет общий бюджет, различает unavailable/skipped/empty/low_quality и partial, продолжает обработку материалов после единичных ошибок.
- Добавлены локальный генератор воспроизводимых image/PDF/DOCX/video fixtures, benchmark OCR/ASR/Vision, русская инструкция записи речи и integration-contract тесты.
- Benchmark скрипт пишет summary JSON отдельно от каталогов first/repeat; smoke-запуск обнаружил и исправил прежнюю коллизию пути summary с артефактами прогонов.

## Проверки текущего рабочего окружения

- Python 3.12.10, существующий `.venv`; `compileall` прошёл.
- Полный pytest после реализации: **73 passed, 0 failed, 0 skipped, 5 предупреждений SWIG/PyMuPDF за 7.18 с.**
- CLI `config validate`, `doctor`, `enrich --help`, benchmark `--help` и генератор fixtures запускаются. `doctor` обнаруживает Python и конфигурацию; Tesseract отсутствует, Faster Whisper ASR выключен, оба компонента диагностируются как необязательные.
- Реальный sandbox benchmark на одном envelope завершился за 0.367 с в первом и 0.096 с в повторном прогоне; материал partial. Пять OCR операций получили `unavailable` (Tesseract не найден), пять Vision операций `failed` (Ollama loopback заблокирован, capabilities не подтверждены), ASR не запускался. Cache hit/miss = 0/0, model calls = 0. WER/CER недоступны: тестовый speech WAV не создан. Это не benchmark модели и не подтверждение OCR/ASR/Vision inference. JSON: [codex_environment_run.json](demo_multimodal/codex_environment_run.json); операции сохранены в соседней папке `_runs`.
- Локальная Ollama в sandbox недоступна (`WinError 10013`); повторный v0.3.2 Vision smoke на реальной модели не выполнен. Ранее подтверждённые v0.3.1 результаты остаются в сохранённом benchmark выше.
- Tesseract, Faster Whisper пакет и Whisper веса не устанавливались. Генератор не нашёл доступный русскоязычный Windows SAPI голос, поэтому видео fixture без звука и не годится для проверки распознавания речи.
- Попытка обновить `uv.lock` не удалась из-за отсутствующих offline package index metadata и заблокированной сети PyPI. После добавления optional `asr` extra lock нужно пересоздать на host с доступом к индексу.

## Команды целевого Windows host

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\generate_multimodal_fixtures.py
.\.venv\Scripts\python.exe scripts\benchmark_multimodal.py --config configs\local.yaml --envelopes-dir docs\demo_ai_foundation\material_envelopes --output docs\demo_multimodal\benchmark_host.json --limit 4 --budget-seconds 5400
.\.venv\Scripts\eduagent.exe enrich --config configs\local.yaml --envelopes-dir docs\demo_ai_foundation\material_envelopes --output docs\demo_multimodal\enriched_host
```

Для реального OCR установить Tesseract 5 с `rus` и `eng` traineddata. Для ASR сначала `uv lock`, затем `uv sync --extra documents --extra local-ai --extra asr --extra test`; предварительно сохранить multilingual модель `Systran/faster-whisper-base` в `models/faster-whisper-base`, включить `multimodal.asr.enabled: true`, проверить наличие `config.json`, `model.bin` и `tokenizer.json`. Задать SHA-совместимый локальный speech reference для WER/CER. Не использовать тишину как ASR подтверждение.

## Ограничения и критерий перехода

v0.3.2 проходит модульные и mock/contract проверки, но реальный host OCR, ASR, обновлённый Vision запрос и полный benchmark ещё должны быть проверены пользователем. Не считать текущий этап принятым до реального host результата для установленных компонентов. Следующий этап v0.3.3 не начат.

## История

- v0.3.1 принят; результаты Ollama хранятся в `docs/demo_local_ai/benchmark_v2.json`.
- v0.2.7 принят; 40 тестов, рекурсивный кэш и mixed_dataset подтверждены пользователем.
- v0.2.3 принят; пользователь подтвердил видео 8 с, 9 кадров, 2 аудиосегмента; pytest 27 passed.
- v0.1.1 принят; 9 тестов, CLI и uv.lock.



