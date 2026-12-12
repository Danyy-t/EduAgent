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
| `id` | string | нет | В одиночном analysis result сохраняет ID `EnrichedMaterial`; в PostgreSQL sync использует стабильный logical `material_id`, отделённый от content digest |
| `subject` | string | нет | LLM: дисциплина или предметная область; `unknown`, если анализа нет |
| `topic` | string | нет | LLM: конкретная тема; отдельно от subject |
| `content` | string | нет (пустая строка допустима схемой) | Детерминированное объединение source text/blocks/tables/OCR/ASR/subtitles. Исходная транскрипция сохраняется без исправления |
| `annotation` | string | нет (пустая строка допустима схемой) | LLM кратко обобщает только исходное содержимое |
| `media_description` | string | да | Сохранённые Vision descriptions; новый Vision inference не запускается |
| `lesson_type` | string | нет | LLM по конфигурируемой таксономии: `theory`, `practice`, `laboratory`, `assessment`, `mixed`, `other`, `unknown` по умолчанию |
| `key_concepts` | list[string] | нет | LLM; повторяющиеся и общие пустые термины удаляются детерминированно |
| `prerequisites` | list[string] | нет | LLM; технически отдельно хранится `basis=explicit/inferred` |
| `learning_outcomes` | list[string] | нет | LLM; формулируются как умения/знания, отдельно хранится explicit/inferred |
| `difficulty` | enum string | нет | LLM: `basic`, `intermediate`, `advanced`, `unknown` |
| `moderation_status` | enum string | нет | `pending`, `approved`, `rejected`, `needs_review`; прежние записи остаются валидны |
| `moderation_score` | number/null | да | Прозрачная метрика по проверенным критериям; `null`, если нет достаточных проверенных данных или операция технически неуспешна |
| `previous_ids` | list[string] | нет | Текущая проекция входящих направленных графовых рёбер; scopes исследовательский/recommended разделены |
| `next_ids` | list[string] | нет | Текущая проекция исходящих направленных графовых рёбер; формируется из того же edge list |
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

## Методическая модерация v0.3.4

`MethodologicalModerationAgent` получает existing `MaterialAnalysisResult`, `EnrichedMaterial` и `ModerationPolicy`. Схемы и алгоритм описаны в [модуле moderation.py](../src/eduagent/moderation.py). Политика содержит digest исходного документа, полный извлечённый текст отдельным artifact, provenance, критерии, оригинальные цитаты и ссылки. Независимые поля политики: `source_text_complete`, `structure_valid`, `interpretation_consistent`, `model_attested_coverage`, `normative_coverage`, `usable_for_evaluation` и `approval_eligibility_basis`. Валидная partial policy может оценивать найденные критерии; полнота и право на approve из этого не следуют. Критерий содержит `kind`, `mandatory` (включая `null`), условия применимости, метод проверки, необязательный явно заданный weight, ambiguity и проверяемую source quote.

`CriterionEvaluation` имеет пять статусов (`passed`, `failed`, `not_applicable`, `insufficient_evidence`, `ambiguous`) и отдельно applicability (`applicable`, `not_applicable`, `unknown`). `evidence`, `applicability_evidence`, `violation_evidence` относятся к разным выводам и не смешиваются. `quote_verified=true` доказывает только буквальное присутствие цитаты в указанном исходном span, не семантическую достаточность. Модель не генерирует решение/score. Нормативные fragments сохраняют цитату, строку, criterion IDs и статус `covered/uncovered/ambiguous`. Консервативная эвристика ограничена короткими простыми правилами и не доказывает полноту произвольной методички. Детерминированное решение сохраняется отдельно: verified mandatory violation может дать `rejected` при eligibility, подтверждённой применимости и evidence; `approved` требует полной policy либо указанного eligibility basis, полного покрытия материала и разрешённых обязательных критериев. Непокрытая policy, unknown mandatory applicability или частичный материал запрещает approve. Отсутствие evidence только по необязательной рекомендации не блокирует approve, но может снизить coverage/score.

`ScoreSummary` хранит `score` / alias `score_on_checked_criteria`, `coverage`, counts checked/applicable/passed/failed/unknown и отдельные `total_criteria`, `applicability_resolved_criteria`, `applicability_resolution_coverage`, `unknown_applicability`. Существующий `coverage` означает checked/applicable и сам по себе не обещает полноту всех критериев. Score считается по checked subset, а не как confidence и не как утверждение полного соответствия. Неизвестная applicability обязательного критерия запрещает approve. Измеримые проверки выполняются по `AnalyticalRecord.content`: слова — число Unicode `\\w+` matches; символы — длина строки Python (Unicode code points, пробелы и пунктуация включены). Аннотация и производные Vision descriptions в подсчёт не включаются. На неполном upstream короткая видимая часть не доказывает нарушение минимума. Если нет проверенных criteria либо операция failed/unavailable, score `null`.

`ModerationResult` хранится отдельно от аналитической строки и содержит analysis/policy digest, `policy_assessment`, criterion evaluations/evidence, technical status, pedagogical decision, score summary, coverage, модель/digest, prompt/schema versions, cache info, timing, usage, warnings/errors и `ManualReview`. Result cache identity исключает timestamps/runtime metrics и включает source/content digests, model digest, rule version, system/evaluation prompt hashes, schema hash и значимые параметры, включая eligibility assessment. При полном result-cache hit `model_calls_current=0`, `tokens_current=0`, prior operation/token usage отмечены historical, текущий replay duration отражает чтение кэша. Policy, operation и result caches различаются. Полностью успешная валидированная partial policy может быть сохранена в policy cache; partial/failed moderation outcome не используется как полный result hit. Основная `AnalyticalRecord` меняет только `moderation_status` и `moderation_score`; исходный content и остальные поля неизменны. Host v3 confirmed offline by user (6 evaluated, decision match 1/6, 24/24 moderation operation-cache hits on replay, result-cache hits 0 because all outcomes partial). v0.3.4 accepted by the user as a working baseline with limitations; D10 remains partial. See [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).

## Идентичность в PostgreSQL v0.4

`AnalyticalRecord` остаётся плоской аналитической схемой ровно из 16 полей. PostgreSQL хранит `material_id` как stable logical identity и `content_digest` как digest версии отдельно; source aliases, fingerprints, provenance, coverage, policy history и criterion evidence вынесены в technical tables. Изменение содержимого создаёт версию существующего логического материала, если source/group identity восстановлена. Статусы `pending`, `approved`, `rejected`, `needs_review` различаются. Approved-use query требует активный successful материал и current successful moderation result, чей content/policy digest совпадает с текущим. Подробности схемы — в [POSTGRES_SCHEMA.md](POSTGRES_SCHEMA.md).

## v0.3.4 applicability semantics

`CriterionEvaluationDraft` requires separate `applicability` and `absence_after_full_review` in the current JSON Schema. An absent applicability field is represented internally as missing/`None` and is distinct from explicit `unknown`. A legacy duplicate status `not_applicable` is normalized to `insufficient_evidence`; it can become N/A only with full coverage and a criterion-specific, source-supported absence basis. An unconditional criterion is always applicable. A conditional criterion requires verified condition-specific citation to be applicable; unrelated criterion evidence is never reused. Explicit `unknown`, partial source coverage, contradictory condition signals or unsupported absence keep applicability unresolved. A cited negative statement is not counted as evidence that the required element is present.

`coverage` retains its existing checked/applicable denominator. Resolution over all policy criteria is reported by `total_criteria`, `applicability_resolved_criteria` and `applicability_resolution_coverage`, rather than changing the meaning of the existing field or adding metadata to the analytical record.

## Education and generated-material boundary

Education calculations operate on the 16-field analytical record only after the repository's current approved-use filter. Graph outputs carry directed edge evidence and derive `previous_ids`/`next_ids` from the same edge set. Gap proposals retain evidence and require explicit user selection. Generated content enters the same typed analysis and moderation contracts as source materials, with `is_generated=true`, stable generated request/material identity, prompt/model operation provenance, and actual moderation status. Rejected and needs-review outputs remain technical history but are excluded from approved-use samples. No real generation result is claimed until a host Ollama/PostgreSQL run is completed.


## Education and generation state at 2026-12-12

D19 graph is implemented in two scopes: research includes current analytical rows and moderation statuses; recommended includes only current active policy-approved rows. Directed edges, evidence, conflicts, unmatched/self-loop/ambiguous prerequisites, graph digest and status are stored separately as stage evidence. previous_ids/
ext_ids are derived from that single edge list. Persistence verifies input digest, exact selected IDs, no duplicates/self edges, reciprocal projections, and recommended acyclicity. No current representative graph export or real PostgreSQL graph persistence was produced in this stabilization run.

D18 exposes LOFO similarity change and a streaming Pearson association with separately computed text-content similarity. content is excluded as the direct correlate, but other attributes may derive from the same source; pairwise comparisons are dependent. Treat results as descriptive, not causal or supervised importance. No current real dataset report was generated here.

D25 gap proposals use only approved rows and partition topic counts by normalized subject + topic. Uncovered prerequisites and ambiguity include evidence and expected role. Underrepresentation is a configured signal, not proof; a human selects any topic before D26 generation.

Generation request IDs are stable for exact same topic/subject/proposal inputs, so retries update the same logical generated identity; an explicit new request ID creates a distinct candidate. This is exact request idempotency, not semantic content merging. Rejected and needs-review generated candidates remain in research history, excluded from approved use. No real generated material was created in this stabilization cycle.
