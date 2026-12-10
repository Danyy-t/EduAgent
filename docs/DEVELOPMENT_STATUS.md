# EduAgent — состояние разработки

Обновлено: 2026-12-11. **v0.3.2 принят пользователем; v0.3.3 Material Analysis Agent реализован в коде и проходит автоматическую проверку. Реальная интеграционная проверка v0.3.3 через локальную Ollama в sandbox пока не выполнена.**

## Актуальное состояние

### v0.3.3 Material Analysis Agent

- Добавлен типизированный аналитический контракт: одна плоская `AnalyticalRecord` содержит 16 предварительных атрибутов; технические метаданные, evidence, происхождение и операции LLM хранятся отдельно в `MaterialAnalysisResult`.
- Реализован `MaterialAnalysisAgent`: content собирается детерминированно из EnrichedMaterial (текст, блоки, таблицы, OCR, ASR, субтитры); существующие Vision-описания добавляются без повторного Vision-инференса. Исходная ASR-транскрипция не переписывается.
- Реализованы структурированные запросы через существующий локальный Ollama/AI Foundation, строгая Pydantic-валидация, версия промпта/схемы, semantic sanity checks, неизвестные значения и частичные статусы. Модерация и образовательные связи остаются pending/пустыми; confidence не выдумывается.
- Добавлены provenance-ссылки по source/artifact и локаторам блоков, таблиц, OCR, ASR, субтитров и Vision. Проверяются источники и артефакты. Ссылки результата ограничены блоками, для которых получен проверенный ответ.
- Реализованы chunking с ограничением количества блоков, агрегирование, сохранение покрытия/пропусков, бюджет на материал и общий CLI deadline. Backend-вызов не обещает немедленного прерывания сверх своего таймаута; превышение фиксируется как предупреждение и partial.
- AI cache использует существующий структурированный operation cache; resume-идентичность учитывает материал и мультимодальное содержимое, хеши промптов, версии правил/схемы, модель/digest, параметры генерации и chunking. Успешные результаты инкрементально возобновляются, force отключает переиспользование.
- CLI `eduagent analyze` читает EnrichedMaterial, поддерживает фильтр материала/лимит/force/resume/deadline и пишет per-material JSON, агрегированные JSON/JSONL и CSV в UTF-8. Списки в CSV сериализуются как JSON-массивы.
- Добавлены локальные acceptance fixtures: 8 воспроизводимых синтетических тематических случаев (ML, математика, физика, биология, гуманитарная область, длинный, недостаточный и prompt injection) и 3 аутентичных v0.3.2 EnrichedMaterial из ранее сохранённого host-run. Эталонные ожидания хранятся отдельно и не передаются модели.
- Добавлен `scripts/benchmark_material_analysis.py`: forced model pass и cache replay, структурная/предметная/topic/evidence оценки, заполненность полей, время, токены, chunks и вызовы. Он не заявляет cold start и пишет результаты только в отдельную demo-директорию.
- Подготовлены конфигурация `analysis` в `configs/local.yaml` и версионированные промпты `prompts/v3/material_analysis/`.

### Текущие проверки v0.3.3

- Полный suite после последней правки промптов и валидации: **87 passed, 4 skipped, 0 failed, 5 SWIG/PyMuPDF warnings за 11.17 с**. Skip: три теста FFmpeg/медиа и один PPTX-видео тест, поскольку внешние инструменты не доступны из sandbox. Четыре пропуска не относятся к Material Analysis.
- Изолированный набор Material Analysis после дополнительных проверок resume: **14 passed, 0 failed**.
- CLI smoke: `analyze --help` показал опции команды. Строгая валидация `configs/local.yaml` прошла.
- `ai doctor` прочитал локальный профиль, но попытка `/api/version` завершилась `WinError 10013` при подключении к `127.0.0.1:11434`; sandbox блокирует loopback. Никакого model output или benchmark результата не создано. Реальный Ollama inference, качество subject/topic, cache replay через Ollama и live benchmark остаются непроверенными.
- `uv lock --check --offline` с cache-каталогом по умолчанию сначала не завершился из-за запрета записи в системный sandbox cache. Повтор с `UV_CACHE_DIR=.uv-cache-check` успешно проверил lock: 58 разрешённых пакетов. `uv sync --check --offline --extra documents --extra local-ai --extra asr --extra test` подтвердил 55 установленных пакетов и `Would make no changes`. Зависимости и `pyproject.toml` для v0.3.3 не менялись.
- Статический benchmark-скрипт и generator запускаются/импортируются тестами; фактический benchmark с qwen3.5:4b здесь не выполнялся.

## Подтверждённая host-приёмка v0.3.2

Пользователь подтвердил результаты ниже. Исторические файлы `docs/demo_multimodal/benchmark_host.json` и `benchmark_host_v2.json` не изменять.

- Окружение: Tesseract 5.4.0 с `rus/eng/osd`, Faster Whisper 1.2.1, CTranslate2 4.9.2, PyAV 18.1.1 (`av>=11,<19`), multilingual Whisper Base, CPU INT8.
- `validate_asr.py`: decode success, 16 kHz, 308352 samples, 19.272 с, 0.043958 с; transcription success, 6.00617 с, RTF 0.31144, WER 0.285714, CER 0.032967, реальные сегменты/word timestamps/probabilities, errors/warnings пусты.
- `benchmark_host_v2.json`, первый проход: 11/11 success, 17 media artifacts, OCR 15 success, ASR 2 success, Vision 15 success, 30 hits/2 misses, Vision model calls 0; 10.3004 с, audio 27.272 с, ASR processing 8.2531 с, RTF 0.30262, ошибок/предупреждений нет. Это не cold-start: OCR/Vision были закэшированы.
- Повтор: 11/11 success, 32 hits/0 misses (OCR 15, ASR 2, Vision 15), Vision calls 0; 1.559 с, ускорение 6.607 раза.
- Полный host pytest: 77 passed, 0 failed, 0 skipped, 5 известных предупреждений SWIG/PyMuPDF, 10.65 с.
- ASR использовал локальные модели и offline-переменные; физическое отключение внешней сети для этого последнего лога отдельно не зафиксировано.

## Область критериев

- **D9** — формирование аналитических записей реализовано структурно; реальное качество предмета/темы и аннотации требует host benchmark и ручной оценки.
- **D16** — предусмотрены поля аналитической записи; moderation остаётся pending, связи пусты, нет полного конкурсного датасета. Критерий пока не закрыт.
- Подготовлена техническая основа полей для D10, D18, D19, D21–D23, D25. Соответствующие модерация, значимость, граф, статистика, поиск пробелов и генерация не реализованы.
- Другие статусы критериев находятся в [SCORING_MATRIX.md](SCORING_MATRIX.md). Наличие схемы или CLI не равно полному выполнению критерия.

## Следующая приёмка

Запустить host acceptance из README при работающей Ollama 0.40.21 или совместимой версии, локально установленной `qwen3.5:4b`, `OLLAMA_NO_CLOUD=1`, сети отключённой по отдельному плану проверки. Сохранить benchmark в `docs/demo_material_analysis/benchmark_host_v033.json`; проверить все 11 inputs, subject/topic, фактические ответы, statuses, field evidence и cache replay. Не заменять host logs фиктивными результатами.

## История

- v0.3.2 — принят пользователем; приняты host OCR/ASR/Vision orchestration, ASR fix и benchmark v2 (факты выше).
- v0.3.1 — принят пользователем; локальный Ollama AI Foundation.
- v0.2.7 — принят пользователем: 40 тестов, recursive cache и mixed_dataset сценарии.
- v0.1.1 — принят пользователем: 9 тестов и CLI validation.
