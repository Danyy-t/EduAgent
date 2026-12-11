# Контракт AI Engine и аналитических результатов

## Политика исполнения

Рабочий провайдер — только Ollama по loopback; облачный режим, платные API, fallback, обязательные ключи, redirects/proxy для локального клиента и автоматическое скачивание моделей запрещены. Текущая конфигурация выбирает `qwen3.5:4b` и `think: false`. Для отключения облачных функций Ollama задаётся `OLLAMA_NO_CLOUD=1`. Эта переменная и проверка loopback не доказывают полную сетевую изоляцию: нужна отдельная host-проверка с отключённой внешней сетью.

## Входные модели

`MaterialEnvelope` — результат `prepare`: material ID, source IDs/files, извлечённый текст, блоки, таблицы, вложенные артефакты и их происхождение. `EnrichedMaterial` — его расширение с OCR/ASR/Vision, timeline, coverage, statuses, errors и warnings. Бинарные медиа в JSON не встраиваются; результат указывает на artifact IDs и пути. См. фактические модели в `src/eduagent/ai_models.py` и `src/eduagent/multimodal_models.py`.

`MaterialAnalysisAgent` не повторяет техническое извлечение и multimodal inference. Он переиспользует сохранённый Vision description, OCR blocks, ASR segments, subtitles, tables и original text.

## Аналитическая запись

Единственная плоская модель основного набора — `AnalyticalRecord`. Она не включает model/provider/provenance/debug поля. Неизвестные смыслы обозначаются `unknown` либо пустым значением только там, где это отражает отсутствие исходных данных.

| Поле | Тип | Nullable | Формирование / источник |
|---|---|---:|---|
| `id` | string | нет | Детерминированный `material_id` из входного EnrichedMaterial |
| `subject` | string | нет | LLM: дисциплина или предметная область; `unknown`, если анализа нет |
| `topic` | string | нет | LLM: конкретная тема; отдельно от subject |
| `content` | string | да (может быть пустым) | Детерминированное объединение source text/blocks/tables/OCR/ASR/subtitles. Исходная транскрипция сохраняется без исправления |
| `annotation` | string | да (может быть пустым) | LLM кратко обобщает только исходное содержимое |
| `media_description` | string | да | Сохранённые Vision descriptions; новый Vision inference не запускается |
| `lesson_type` | string | нет | LLM по конфигурируемой таксономии: `theory`, `practice`, `laboratory`, `assessment`, `mixed`, `other`, `unknown` по умолчанию |
| `key_concepts` | list[string] | нет | LLM; повторяющиеся и общие пустые термины удаляются детерминированно |
| `prerequisites` | list[string] | нет | LLM; технически отдельно хранится `basis=explicit/inferred` |
| `learning_outcomes` | list[string] | нет | LLM; формулируются как умения/знания, отдельно хранится explicit/inferred |
| `difficulty` | enum string | нет | LLM: `basic`, `intermediate`, `advanced`, `unknown` |
| `moderation_status` | enum string | нет | Сейчас всегда `pending`; методическая модерация ещё не реализована |
| `moderation_score` | number/null | да | Сейчас всегда `null`; оценка не подменяется |
| `previous_ids` | list[string] | нет | Сейчас `[]`; образовательный граф ещё не реализован |
| `next_ids` | list[string] | нет | Сейчас `[]`; образовательный граф ещё не реализован |
| `is_generated` | boolean | нет | Сейчас `false`; материал не создан генератором EduAgent |

Качество смысла не выводится из того, что JSON прошёл схему. Для этого в metadata отдельно указывается `semantic_quality_status=not_manually_reviewed`.

## Технический результат и evidence

`MaterialAnalysisResult` содержит `{record, metadata}`. Metadata включает material/source IDs, content/config identity digest, analyzer/schema/prompt versions, provider/model/model digest, status (`success`, `partial`, `failed`, `insufficient_content`), структурную валидацию, provenance/context, явную/предположительную основу prerequisite/outcome, операции AI, chunk coverage, метрики, время, ошибки и предупреждения. Новые результаты не заполняют field-level references, если полевая поддержка отдельно не проверялась: `field_level_support_status=not_evaluated`.

`EvidenceReference` содержит `source_id`, необязательный `artifact_id`, kind, locator (например block/page/slide/sheet, OCR block, ASR segment/time range) и доступный SHA-256. Ссылки формирует система только из фактически существующих входов. Модель не генерирует source IDs или цитаты. Проверка сверяет источник, владельца artifact, позиции блоков/таблиц, результат OCR/Vision и временные интервалы ASR/subtitle. Это `evidence_reference_integrity`, не подтверждение содержания каждого поля. `context_considered` — контекст, переданный успешным chunk-вызовам; при ambiguous source автоматическая привязка отсутствует. Для partial результатов references относятся только к чанкам с валидным структурированным ответом.

В `metadata.chunking` числа имеют следующую семантику: `chunks_total` — все созданные фрагменты; `chunks_selected` — выбраны bounded policy; `chunks_attempted` — inference вызван; `chunks_processed` — получен валидный structured result; `chunks_failed` — попытка неуспешна; `chunks_skipped` — не запущены, включая ограниченные budget. `coverage_by_chunks=chunks_processed/chunks_total`; `coverage_by_chars` — доля уникальных символов исходного контента, приходящаяся на обработанные chunks. Это прокси объёма обработанного текста, не смыслового покрытия.

Не заполняются искусственные уверенность, moderation score, транскрипция, ответ модели, значения токенов или timings.

## Cache и ошибки

AI operation cache переиспользует существующий `AIOperationCache`; кэшируются только валидные успешные structured outputs. Cache key учитывает содержимое операции, source/media digests, model/digest, generation settings, prompt/schema versions и параметры chunking/rules. Повторный cache result отмечает usage как historical; текущие model calls/tokens отделены.

Material resume digest включает материал и его мультимодальное содержимое, SHA-256 промпт-файлов, хеш JSON Schema, версии обработки, модель/digest и generation/chunk settings. Resume принимает только status=success; partial/failed/insufficient записываются и могут быть пересчитаны. Force принудительно обходит operation cache. Сбой одного материала не блокирует обработку следующих; CLI сохраняет per-material checkpoints.

## Экспорт

- отдельный `<material_id>.json` содержит record и metadata;
- `analysis.json` содержит schema version, run summary и полные результаты;
- `analysis.jsonl` — одна полная пара record/metadata на строку;
- `analysis.csv` содержит только поля `AnalyticalRecord`. Списки представлены как JSON-массивы, кодировка UTF-8 BOM для Excel.

## Пример результата без вымышленного model output

Ниже — реальная структура контракта, а не утверждение о завершённом inference. LLM-поля оставлены неопределёнными до Ollama host-run:

```json
{
  "record": {
    "id": "<material_id из EnrichedMaterial>",
    "subject": "unknown",
    "topic": "unknown",
    "content": "<детерминированный исходный текст, OCR/ASR, таблицы и субтитры>",
    "annotation": "",
    "media_description": "<только уже сохранённые Vision descriptions>",
    "lesson_type": "unknown",
    "key_concepts": [],
    "prerequisites": [],
    "learning_outcomes": [],
    "difficulty": "unknown",
    "moderation_status": "pending",
    "moderation_score": null,
    "previous_ids": [],
    "next_ids": [],
    "is_generated": false
  },
  "metadata": {
    "material_id": "<тот же material_id>",
    "source_ids": ["<source_id из входа>"],
    "status": "failed",
    "structural_validation_status": "not_evaluated",
    "semantic_quality_status": "not_manually_reviewed",
    "field_evidence": {},
    "errors": ["<реальная ошибка операции, если она произошла>"]
  }
}
```

Полноценные фактические host records сохраняются benchmark-скриптом в `docs/demo_material_analysis/` после запуска Ollama. Текущий Codex sandbox не смог подключиться к локальному серверу, поэтому модельный output здесь не создан.

## Статус технических host результатов

v0.3.2 host benchmark принят пользователем: 11 материалов success, 15 OCR, 2 ASR, 15 Vision; повтор cache pass 32 hits/0 misses, 1.559 с. ASR reference WER 0.285714, CER 0.032967. См. [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md). Эти числа не являются v0.3.3 аналитическими результатами и не подтверждают semantic accuracy.
