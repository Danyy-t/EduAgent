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
 A -. будущий этап .-> V[Методическая модерация]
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

`moderation_status=pending`, `moderation_score=null`, `previous_ids=[]`, `next_ids=[]`, `is_generated=false`. Эти значения отражают состояние системы, не смысловые выводы. D10/moderation и построение образовательных связей не входят в этап. Host benchmark до последних поправок показал 90.91% subject и 90% topic string-match на 11 небольших записях; это не оценка общей семантической точности. Числа и ошибки описаны в DEVELOPMENT_STATUS.

## Cache, resume и экспорт

Структурированные AI operations используют общий атомарный AI cache. Ключ учитывает текст chunk, локальные медиа digest, тип операции, выбранную модель и доступный digest, generation options, prompt/schema versions, контекст операций и правила chunking. Failed, malformed, truncated и не прошедшие структурную проверку ответы нельзя повторно использовать как success.

`analyze` атомарно записывает JSON для каждого материала и агрегированный JSON/JSONL/CSV. Resume принимает только валидный успешный результат с совпавшей идентичностью содержимого, текущего локального model digest, схемы/промптов, параметров обработки. `--force` принудительно обходит кэш. В CSV списки представлены как UTF-8 JSON-массивы.

## Целевые компоненты следующих этапов

- PostgreSQL repository и идемпотентный upsert.
- Извлечение/оценка методических критериев, модерация с evidence.
- Значимость признаков и объяснимые зависимости образовательного графа.
- Профилирование атрибутов, редкие темы и генерация с повторной модерацией.
- Статистическая отчётность и интерфейс.

Эти направления описывают дорожную карту, не текущее покрытие. Детальные статусы критериев находятся в [SCORING_MATRIX.md](SCORING_MATRIX.md).
