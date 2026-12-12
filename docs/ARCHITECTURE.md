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
 R --> P[PostgreSQL v0.4: материалы + версии + checkpoints]
 P -. v0.5 после приёмки .-> C[Образовательные связи и статистика]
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

Policy extraction создаёт типизированную `ModerationPolicy` с source SHA-256, извлечённым текстом, provenance, проверяемыми цитатами и критериями. `source_text_complete`, `structure_valid`, `interpretation_consistent`, `model_attested_coverage`, `normative_coverage`, `usable_for_evaluation` и `approval_eligibility_basis` отражают независимые свойства. Неполная, но пригодная policy оценивает имеющиеся критерии, не выдавая себя за полную. Ограниченная проверка исходных предложений/пунктов ищет нормативные маркеры и требует точного покрытия полной короткой фразы; пропуск, exception, списочная/сложная формулировка остаётся incomplete/ambiguous и блокирует approve. Это узкий консервативный барьер для простых документов, не универсальная семантическая гарантия. Policy cache отделён от extraction, enrichment, analysis и moderation result caches; валидная usable partial policy может повторно использоваться.

Обязательность (`mandatory`) и условие (`applicability_condition`) независимы. Conditional без условия или при противоречивой интерпретации остаётся ambiguous, политика становится partial. Подтверждённые количественные ограничения min/max слов и символов переводятся в детерминированные проверки; диапазон принимается только для одной поддерживаемой единицы. Слова считаются Unicode-токенами `\\w+` в исходном `AnalyticalRecord.content`; символы — Python Unicode code points с пробелами и пунктуацией. `annotation` и производные vision descriptions не участвуют в измерении. При неполном upstream короткий видимый текст не даёт ложного провала минимума.

Для материала система объединяет доступные исходные текстовые блоки, таблицы и сохранённые OCR/ASR/subtitles/Vision результаты с provenance. LLM проверяет несколько критериев одним Structured JSON запросом на chunk/group; длиновые ограничения проверяются локально. Цитаты модели должны точно присутствовать в предоставленном source span и ссылаются только на его валидный source/artifact. Производные subject/topic/annotation остаются подсказками, не доказательствами.

Оценки применимости, положительного соответствия и нарушения имеют отдельные цитаты. `_merge_evaluations` не переносит evidence между drafts: конфликт supported pass/violation становится ambiguous. Прямое подтверждённое нарушение можно учитывать локально; вывод об отсутствии допустим лишь при полном покрытии всех chunks. Unknown применимость mandatory критерия блокирует approve. Отсутствие evidence только по необязательной рекомендации не блокирует approve; её неисполнение может снижать score checked subset. Неполная/ambiguous policy, неполное исходное содержимое и неполное покрытие блокируют approve.

Детерминированный decision engine возвращает `approved`, `rejected` или `needs_review`. Approve требует полной модельно аттестованной policy либо узкой eligibility по полностью покрытым простым нормативным фрагментам, плюс полного анализа материала и разрешённых применимых обязательных критериев. Verified mandatory failure может дать reject только при подтверждённой применимости и допустимом eligibility basis. Score имеет явную метку `score_on_checked_criteria` и показывает applicable/checked/passed/failed/unknown/unknown applicability/coverage. Это не оценка уверенности и не полное соответствие при неполном покрытии. Result cache использует стабильные содержательные digests, model digest, rule/prompt/schema versions и параметры. На полном result cache hit current calls/tokens сбрасываются в ноль; использованные ранее значения остаются historical. Неуспешные/partial ответы не кэшируются как полные решения.

Основная запись получает изменения только в moderation status и score. Подробный версионируемый `ModerationResult` хранится отдельно с критериями, evidence, coverage, policy assessment, policy/model/prompt/schema digests, usage, errors и ручным review полем. v0.3.4 принят пользователем как рабочая базовая реализация с ограничениями. Host benchmark v3 подтвердил реальные offline calls и отсутствие технических ошибок у 6 материалов, но совпадение решений составило 1/6 на проверенной synthetic suite; D10 остаётся частичным. Unit/regression suite не заменяет проверку настоящей модели и конкурсной методички.

## Cache, resume и экспорт

Структурированные AI operations используют общий атомарный AI cache. Ключ учитывает текст chunk, локальные медиа digest, тип операции, выбранную модель и доступный digest, generation options, prompt/schema versions, контекст операций и правила chunking. Failed, malformed, truncated и не прошедшие структурную проверку ответы нельзя повторно использовать как success.

`analyze` атомарно записывает JSON для каждого материала и агрегированный JSON/JSONL/CSV. Resume принимает только валидный успешный результат с совпавшей идентичностью содержимого, текущего локального model digest, схемы/промптов, параметров обработки. `--force` принудительно обходит кэш. В CSV списки представлены как UTF-8 JSON-массивы.

## PostgreSQL и инкрементальная синхронизация v0.4

`eduagent sync` — единый orchestration entry point: на каждом запуске обновляет inventory/manifest, вызывает имеющийся extraction cache, grouping, envelope/enrichment, analysis и, если настроена методичка, moderation. Успешные неизменившиеся результаты пропускают дорогостоящую AI-обработку; при изменении source или pipeline появляется новая проверка и версия. Удаление подтверждается только после успешного полного inventory; временно недоступный root создаёт partial run, но не деактивирует ранее известные материалы. Аналитическая запись сохраняет текущие 16 полей `AnalyticalRecord`; технические версии, происхождение, coverage, stage/run history, ошибки и moderation details находятся отдельно.

`source_id` и `material_id` текущих JSON — технические alias/представления входа. PostgreSQL хранит стабильные `source_identity_id` и `material_id` отдельно от `content_digest`. Файл редактируется — сохраняется logical ID и появляется content version. Перенос/переименование восстанавливается по тому же URI или единственному точному content digest; при неоднозначном совпадении идентичность не сливается. Folder/file grouping использует root-scoped keys; manifest ID — явный ключ оператора. Семантическое объединение запрещено.

Каждый repository method открывает короткую транзакцию; inference выполняется между транзакциями. Run и стадийные checkpoints хранят `pending/success/partial/failed/stale/skipped`, индивидуальная analytical запись + content version + processing metadata записываются атомарно. Общий deadline ограничивает запуск новых операций; незавершённые материалы можно возобновить через AI/extraction cache и resumable analysis. Partial outputs хранятся, но не считаются полным synchronization hit. Схема `eduagent` версии 1 создаётся `create_all`; автоматические миграции существующих таблиц пока не входят в v0.4.

Moderation results содержат content digest, policy digest/version, operation status, decision, score summary и отдельные criterion evaluations: mandatory, applicability, evidence и полный результат. Content/pipeline change сбрасывает старое approve в `pending`; policy change требует `needs_review`. Устаревшие решения исключаются из активной approved-use выборки. История материала и rejected результата сохраняется.

## Educational analytics and graph scopes

`analyze_feature_importance` excludes IDs, moderation and technical metadata. It streams pairwise similarity accumulation for LOFO and Pearson association between non-content attribute similarity and separately computed content similarity. LOFO is a descriptive ablation, not causal/supervised importance. Pair observations are dependent; some attributes may have been derived from the source text; no p-values or causal claims are produced. Correlation is undefined for constant/insufficient values and carries an explicit status.

`build_education_graph(..., graph_scope="research")` includes all current analytical rows with their actual moderation status. `graph_scope="recommended"` filters to current approved-use selection. A directed edge `A -> B` means evidence supports studying A before B: B declares a prerequisite supported by an outcome taught by A. Mere thematic similarity is insufficient. Self-loops, ambiguous prerequisite matches and SCC cycles remain explicit conflicts; unsupported/cyclic edges are excluded from the recommended DAG. Each node has mutually consistent `previous_ids` and `next_ids` derived from the edge list. PostgreSQL persistence rechecks exact corpus selection, record digest, edge uniqueness, projections and recommended acyclicity inside a short transaction. Research and recommended graph stages are stored separately; persistence never performs semantic merges.

`propose_topic_gaps` uses only approved materials and groups exact normalized topics by normalized subject. It emits evidenced uncovered prerequisites, configured within-discipline underrepresentation signals and ambiguous matches. Low frequency is not proof of curriculum need; proposals carry evidence, related materials and expected role, and generation requires explicit user selection. Missing transitions are not guessed in the absence of sequence evidence.

## Generation boundary

`education generate` requires a user-selected topic or proposal. Exact repeated inputs receive stable default request identity, preventing duplicate logical records for the same request; an explicit distinct request ID is available when a separate candidate is intended. This is idempotency, not semantic deduplication. The workflow retains generated, rejected and needs-review records with actual moderation outcomes; only the separate current approved selection is recommended for educational use. Real local model + PostgreSQL generation acceptance is still outstanding.

## Current stabilization and acceptance boundary

Moderation freshness uses an explicit active policy pointer scoped to the configured PostgreSQL database/schema. Policy activation immediately closes approved-use selection and preserves each material's last evaluated policy digest until the sync planner classifies work. All discovered stale materials are planned in one short transaction before inference. Changes to content/analysis pipeline invalidate dependent results; a policy/moderation-only change reruns moderation and reuses valid analysis. Writes reject stale content/policy digests transactionally. Partial inventories preserve identities and healthy-root approvals while marking only observed changed/unavailable material sources stale; no deletion inference occurs from an incomplete scan.

Fingerprints are stage-specific and include the actual used prompt file bytes, schema versions, algorithm/extractor/grouping versions, local model digest when verified, and relevant settings. Unknown model digests prevent trustworthy reuse for the affected AI identity. README/documentation/test edits are intentionally excluded.

Current verification is 215 passed, 11 skipped, 0 failed, 7 warnings; see `results/stabilization_20261212/pytest.junit.xml`. SQLite incremental replay passed but does not establish real PostgreSQL grants, dialect, concurrency or crash recovery. Current sandbox cannot reach host Ollama or FFmpeg and has no test DSN. Exact evidence boundaries are tracked in [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) and [SCORING_MATRIX.md](SCORING_MATRIX.md).