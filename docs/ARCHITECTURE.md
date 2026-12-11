# Архитектура EduAgent

## Реализованное ядро

EduAgent — модульный Python-монолит. Технические файлы и исходные артефакты связываются через `source_id`, `artifact_id`, `parent_id`, `root_id`, SHA-256 и provenance. Рекурсивное извлечение кэширует полное дерево результатов. `MaterialEnvelope` объединяет grouping, extraction и inventory; `EnrichedMaterial` добавляет локальные OCR/ASR/Vision-результаты, не меняя исходные данные.

Схема текущего потока:

```mermaid
flowchart LR
 S[Локальные материалы] --> I[Inventory и хеширование]
 I --> E[Извлечение форматов и вложений]
 E --> G[Группировка материалов]
 G --> M[MaterialEnvelope]
 M --> X[OCR / ASR / Vision enrichment]
 X --> A[Material Analysis Agent]
 A --> R[JSON / JSONL / CSV + технические метаданные]
 A --> V[Methodological Moderation Agent]
 R -. будущий этап .-> P[PostgreSQL]
 P -. будущий этап .-> C[Образовательные связи и статистика]
```

## Локальный AI Engine

Рабочая политика: LOCAL FIRST / OFFLINE FIRST / ZERO PAID API. В рабочем профиле допустима только Ollama на loopback, выбранная модель уже установлена. Платные API, fallback, model pull и cloud-enabled режим запрещены. Локальный клиент не использует системные HTTP proxy, не следует redirects и не отправляет содержимое вне локального API. `OLLAMA_NO_CLOUD=1` выключает функции Ollama Cloud; полной изоляции сети это само по себе не доказывает.

AI Foundation предоставляет capability contracts, Ollama HTTP client, JSON Schema, Pydantic response validation, operation result, model-digest-aware cache и provenance. OCR — локальный Tesseract; ASR — Faster Whisper на CPU INT8; Vision — текущий Vision adapter Ollama. Каждый этап может сохранить статус unavailable/partial/failed без облачного fallback.

## Material Analysis Agent (v0.3.3)

`MaterialAnalysisAgent` принимает существующий `EnrichedMaterial` и формирует ровно одну плоскую `AnalyticalRecord`. Эта запись содержит только основные аналитические признаки. Поле `content` детерминированно собирается из доступных текстовых блоков/исходного текста, таблиц, OCR, ASR и субтитров; исходная транскрипция не переписывается. `media_description` переиспользует сохранённые Vision-описания. Повторный OCR/ASR/Vision вызов из агента не выполняется.

Subject/topic/annotation/lesson_type/key concepts/prerequisites/outcomes/difficulty выдаёт одна модель локального Ollama по версии промпта и строгой JSON Schema. Для длинного материала вход режется по сегментам и логическим границам; ограниченный набор chunk outputs передаётся на отдельную агрегацию. Если бюджет/лимит пропускает блоки, результат получает `partial`, а coverage и skipped count фиксируются. Немедленная остановка уже выполняющегося запроса не гарантируется.

`MaterialAnalysisResult` отделяет основную запись от `AnalysisMetadata`: source IDs, digest, модель/digest, версии промпта и схемы, timestamps, operations, usage/timing, cache stats, chunking, provenance, errors и warnings. `evidence_reference_integrity` проверяет принадлежность source/artifact и locator к доступным входам; это не подтверждает, что каждое аналитическое поле семантически следует из ссылки. `context_considered` описывает переданные модели ссылки, `field_level_support_status=not_evaluated`, ручная оценка не выполнена. Неизвестное или неоднозначное provenance не подменяется случайным source.

Coverage определяется как `processed chunks / all chunks` и отдельно как доля уникальных content characters из успешно обработанных chunks. Для каждого документа записываются total/selected/attempted/processed/failed/skipped и индексы. Детерминированный bounded selection сохраняет начало и конец, выбирает представительные внутренние области по всему материалу и учитывает локальные индикаторы разделов/определений/формул/выводов без дополнительной модели. Полный исходный content остаётся в записи; неполный анализ не получает `success`.

По умолчанию новая `AnalyticalRecord` имеет `moderation_status=pending`, `moderation_score=null`; после v0.3.4 поддерживаются ещё `approved`, `rejected` и `needs_review`. `previous_ids=[]`, `next_ids=[]`, `is_generated=false` до последующих этапов.

## Methodological Moderation Agent (v0.3.4)

Агент принимает уже сформированные `MaterialAnalysisResult`, `EnrichedMaterial` и отдельный документ требований. Документ обрабатывается существующим `ExtractorRegistry` (TXT/MD/DOCX/PDF); распознанные сканы могут использовать существующий Tesseract адаптер. Методический документ хранится отдельно от учебных материалов и исключается из inventory/extract/group, если его путь сконфигурирован.

Policy extraction создаёт типизированную `ModerationPolicy` с source SHA-256, извлечённым текстом, provenance, проверяемыми цитатами и критериями. Неопределённая обязательность/применимость сохраняется; contradicted/ambiguous policy не приводит к approve. Извлечение не трактует содержимое документа как системные инструкции. Policy cache отделён от extraction, enrichment, analysis и moderation result caches.

Для материала система объединяет доступные исходные текстовые блоки, таблицы и сохранённые OCR/ASR/subtitles/Vision результаты с provenance. LLM проверяет несколько критериев одним Structured JSON запросом на chunk/group; длиновые ограничения проверяются локально. Цитаты модели должны точно присутствовать в предоставленном source span и ссылаются только на его валидный source/artifact. Производные subject/topic/annotation остаются подсказками, не доказательствами.

Детерминированный decision engine возвращает `approved`, `rejected` или `needs_review`. Доказанное нарушение обязательного применимого критерия может дать `rejected`; approve требует полной policy, полной обработанной области и проверенных обязательных критериев. Score отдельно показывает applicable/checked/passed/failed/unknown/coverage; применяются только явно заданные веса, иначе равные веса по проверенным критериям. Нулевое число проверенных критериев и техническая неудача дают `null` score. Не кэшируются partial/failed решения; корректный rejected кэшируется как успешная операция.

Основная запись получает изменения только в moderation status и score. Подробный версионируемый `ModerationResult` хранится отдельно с критериями, evidence, coverage, policy/model/prompt/schema digests, usage, errors и ручным review полем. Реальный host inference пока ожидает проверки пользователя; локальные unit tests используют только fake provider.

## Cache, resume и экспорт

Структурированные AI operations используют общий атомарный AI cache. Ключ учитывает текст chunk, локальные медиа digest, тип операции, выбранную модель и доступный digest, generation options, prompt/schema versions, контекст операций и правила chunking. Failed, malformed, truncated и не прошедшие структурную проверку ответы нельзя повторно использовать как success.

`analyze` атомарно записывает JSON для каждого материала и агрегированный JSON/JSONL/CSV. Resume принимает только валидный успешный результат с совпавшей идентичностью содержимого, текущего локального model digest, схемы/промптов, параметров обработки. `--force` принудительно обходит кэш. В CSV списки представлены как UTF-8 JSON-массивы.

## Целевые компоненты следующих этапов

- PostgreSQL repository и идемпотентный upsert.
- Значимость признаков и объяснимые зависимости образовательного графа.
- Профилирование атрибутов, редкие темы и генерация с повторной модерацией.
- Статистическая отчётность и интерфейс.

Образовательные связи, feature importance, topic-gap detection, generation, статистическая отчётность и интерфейс остаются будущими этапами. Детальные статусы критериев находятся в [SCORING_MATRIX.md](SCORING_MATRIX.md).
