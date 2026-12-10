# EduAgent — состояние разработки

Обновлено: 2026-12-11. Текущий этап: **v0.3.1 Local AI Integration — код стабилизирован; повторная приёмка реального Ollama после обновления benchmark ожидает запуска на host**.

## Актуальное состояние

- Сохранён Extraction Engine v0.2.7. Документные и мультимедийные извлекатели не переписывались.
- Локальная конфигурация `configs/local.yaml` использует Ollama по loopback; модель и роли задаются конфигурацией. Для рабочего профиля запрещены платные API, cloud provider, облачный fallback и автоматическая загрузка моделей. В `OllamaProvider` выключены redirects и HTTP proxy из окружения.
- `MaterialEnvelope` собирается командой `prepare` и сохраняет идентификаторы источников, файлы, блоки, таблицы, медиаартефакты и provenance без включения больших бинарных данных.
- Ollama adapter поддерживает `/api/version`, `/api/tags`, `/api/show`, `/api/chat`, текст, структурированные ответы с JSON Schema и локальные изображения. Ollama-reported capability проверяется для completion и vision.
- Структурированный результат проходит Pydantic-проверку. Неполные ответы и `done_reason=length` не считаются успехом. Генерационные counters Ollama сохраняются; скорость токенов не рассчитывается из шумных однократных/микроскопических измерений.
- AI cache атомарный и привязан к содержимому, модели/digest, параметрам генерации, типу операции и версиям prompt/schema. Локальный Ollama cache обходится, если digest нельзя установить. Повреждённые или невалидные результаты не становятся cache hit. Семантический cache требует явной версии quality validator. `force` выполняет свежий запрос.
- Структурная валидность и семантическая проверка разделены. Benchmark quality validator сохраняет исходный ответ модели, отмечает прошедшие/непрошедшие проверки, а семантически не прошедший ответ не записывает как пригодный cache result.
- Benchmark v2 охватывает краткий русский ответ, три синтетических примера из разных дисциплин, Vision, повтор кэшированного текстового запроса и реакцию на `num_predict=1`. Он пишет в `benchmark_latest.json` по умолчанию и не перезаписывает исторический `benchmark.json`.
- Тестовое изображение сформировано заново локально; подписи центрируются и подгоняются под область фигур.

## Проверки в текущем рабочем окружении

- Python `.venv`: 3.12.10; системные FFmpeg/FFprobe заданы через `EDUAGENT_FFMPEG` и `EDUAGENT_FFPROBE`.
- Полный pytest после изменений: **61 passed, 0 failed, 0 skipped, 5 warnings за 5.08 с**. Пять предупреждений — SWIG/PyMuPDF deprecation warnings при document fixture tests.
- `configs/local.yaml` повторно принят CLI строгой проверкой конфигурации после всех изменений.
- `compileall` прошёл для `src` и `scripts`.
- Новый benchmark действительно запущен, но sandbox запретил подключение к `127.0.0.1:11434` (`WinError 10013`). Результат зафиксирован в `docs/demo_local_ai/benchmark_codex_environment.json` со статусом `preflight_status=unavailable`; это не результат работы модели.
- Один промежуточный полный прогон дал разовый отказ проверки встроенного PPTX-видео; тест прошёл отдельно и затем ещё раз в полном успешном запуске. Последний полный запуск использовал явные пути FFmpeg/FFprobe и не имел пропусков.
- Новые синтетические материалы benchmark лежат в `tests/fixtures/ai_quality_cases.json`; промпт — `prompts/v2/benchmark_lesson_card.txt`.

## Подтверждённые пользователем host результаты до текущих изменений

Пользователь подтвердил Ollama 0.40.21, установленную `qwen3.5:4b`, реальную генерацию текста и JSON API, а также реальное распознавание красного круга и синего прямоугольника. Host pytest на тогдашнем коде: **56 passed, 0 failed, 0 skipped, 5 warnings за 5.36 с**.

Ранее полученный `docs/demo_local_ai/benchmark.json` сохранён байт-в-байт в `docs/demo_local_ai/history/benchmark_host_acceptance_2026-12-10.json` (SHA-256: `68337CD813336DAFB0C586072D55228177EEB751F119ABA42179BDCFE0CC3406`). Это историческая фактическая запись. Она показала структурно валидный, но семантически неверный lesson card: `subject` был названием метода, а `topic` — «Определение и назначение». Vision распознал обе фигуры. Повтор структурного результата был cache hit, хотя смысловая проверка провалилась; код benchmark/cache теперь исправлен, но обновлённый host benchmark ещё не запускался.

Предыдущая host-проверка подтвердила старый benchmark и старый fixture, но не закрывает проверку улучшенного prompt v2, multi-discipline quality cases, force, digest fallback и обновлённого cache поведения.

## Host-приёмка, которую осталось выполнить

В PowerShell из корня проекта при запущенном Ollama и установленной модели:

```powershell
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\create_local_ai_demo.py
.\.venv\Scripts\python.exe scripts\benchmark_ollama.py --config configs\local.yaml --output docs\demo_local_ai\benchmark_v2.json --max-seconds 900 --force
```

Просмотреть каждый `structured_quality_cases[*]`: `structural_status` и `semantic_quality_status` — независимые сигналы. Требовать реальные subject/topic matches, обе true Vision-проверки, и cache hit без model call только для результата, прошедшего quality checks. Для полной offline-приёмки повторить тесты с отключённой внешней сетью; одного `OLLAMA_NO_CLOUD=1` и loopback-URL для такой гарантии недостаточно.

## Известные ограничения и backlog

- Реальная проверка Ollama после новых изменений и отключённой внешней сети ещё не выполнена в этой среде.
- Качество локальной модели не гарантируется схемой JSON; требуется ручная/правиловая проверка предметных ожиданий в последующих агентах.
- Performance на соревновательном i7-8700 не измерена; домашняя скорость не переносится на другое оборудование.
- OCR/Tesseract, ASR/Faster Whisper, полноценные analysis/moderation/generation agents, embeddings, PostgreSQL, education graph, reports, UI и portable bundle относятся к следующим этапам.
- Extraction backlog: строгая квота временного диска до записи, scene detection, pHash, дополнительное покрытие редких форматов и потоков.

## История

- v0.3.1 AI Foundation до живой интеграции: 45 passed; созданы MaterialEnvelope, contracts, структурированный разбор, cache и prompts v1.
- v0.2.7 Extraction Stabilization принято: 40 passed; рекурсивный cache и смешанный набор подтверждены пользователем.
- v0.2.3 Audio & Video принято: 27 passed; пользователь подтвердил видео 8 секунд, 9 кадров и 2 аудиосегмента.
- v0.1.1 Core Validation принято: 9 тестов, CLI и uv.lock.
