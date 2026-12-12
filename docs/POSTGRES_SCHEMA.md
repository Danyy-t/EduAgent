# PostgreSQL v0.4.1: модель хранения и host-приёмка

## Host evidence through v0.4.2 / incremental boundary v0.4.3

Пользователь подтвердил на PostgreSQL 16.16 Windows host две фазы Storage acceptance: A 4/4 и B 4/4; полный host pytest — 165 passed, 0 failed, 0 skipped, 7 warnings. Ранняя попытка 2 passed/2 failed сохранена в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) как история. Это доказательство PostgreSQL Storage, не полного `sync`/D12.

Для полной v0.4.3 incremental приёмки на отдельных primary и destination схемах в DML-only режиме см. [INCREMENTAL_HOST_ACCEPTANCE.md](INCREMENTAL_HOST_ACCEPTANCE.md). Runner запускает реальные `sync_sources` сценарии S01–S12 и snapshot round-trip S14, а также PostgreSQL lock/FK checks S13/S15. Только дорогие AI boundaries заменяются deterministic typed doubles; настоящий Ollama вызов запрещён. Полное host выполнение ещё ожидается и не объявляется принятым.

## Текущая граница стабилизации — 2026-12-12

Свежие unit/SQLite regressions проходят для policy freshness, stale-write rejection, batch invalidation, retry после interruption, selective source drift и graph input consistency. Реальная PostgreSQL host revalidation этих правок не выполнялась в текущем окружении (test DSN отсутствует). Исторические host acceptance artifacts сохраняются, но не заявляются как повторный тест текущего кода. DDL/schema v1 этим циклом не менялись.

При неполном inventory система не удаляет и не деактивирует источники. Она адресно помечает stale только материал с наблюдаемым изменившимся digest либо материал, чьи источники лежат под недоступным путём; здоровые unrelated roots сохраняются. Новая policy активируется через явный pointer в `processing_runs.summary`, scoped к настроенной БД/схеме. Digest последней реально оценённой политики материала сохраняется до планирования, чтобы sync мог выполнить только moderation stage.

## Контракт и таблицы

Основная `eduagent.materials` строится по актуальной Pydantic-схеме `eduagent.analysis.AnalyticalRecord` и содержит ровно 16 атрибутов: `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, `is_generated`. Allowed states `pending/approved/rejected/needs_review` сохраняются явно. Перечни полей не выводятся из устаревших документов.

| Таблица | Назначение |
|---|---|
| `materials` | Текущая аналитическая запись, 16 полей |
| `schema_versions` | Версия компонента EduAgent; текущая v1, неизвестная версия отклоняется |
| `source_identities`, `source_aliases` | Стабильная идентичность источника отдельно от path-derived `source_id`, URI и текущего SHA-256 |
| `material_identities`, `material_sources` | Стабильная логическая группа, режим/ключ группировки и состав источников |
| `material_versions` | История аналитических записей и fingerprints по `content_digest`; unique `(material_id, content_digest)` |
| `material_processing` | Current digest pipeline, status, stage states, coverage, provenance, errors, warnings и current policy digest |
| `processing_runs`, `material_stage_runs` | Общий deadline, статус запуска, summary/error и журнал индивидуальных стадий |
| `methodology_policies` | Версионируемые извлечённые политики по digest |
| `moderation_results`, `criterion_evaluations` | Решение/score/full result и отдельная оценка каждого критерия с mandatory, applicability и evidence |

Подробные объекты/артефакты и material envelope остаются в текущей файловой структуре и кэше Extraction Engine; БД получает provenance/fingerprints и ссылки, а не произвольное копирование бинарных payloads.

## Identity и инкрементальная обработка

- Для точного URI существующий stable source ID сохраняется при редактировании содержимого.
- При move/rename допускается перенос идентичности только по уникальному exact SHA-256 совпадению. Если одинаковый digest принадлежит нескольким потенциальным источникам, идентичности не склеиваются.
- Для `file` logical identity следует stable source identity; `folder`/`filename`/`auto` используют root-scoped logical keys и точное полное membership для восстановления после move; `manifest` использует явно заданный оператором group/title key. Семантическое слияние не выполняется.
- `content_digest` версии включает grouping mode, stable source IDs и хэши каждого source. Он не является `material_id`.
- Добавление/изменение вызывает нужные stages и записывает новую content version с прежним logical ID, если материал опознан как тот же. Удалённая группа становится stale/inactive, история не удаляется.
- Успешные неизменившиеся материалы пропускают LLM operations. Extraction/enrichment/AI caches учитывают собственные входы; `--force` принудительно обходит их. Partial результат хранится для продолжения, но не считается complete synchronization hit.

## Транзакции и moderation freshness

Инициализация/каждый метод записи использует короткую транзакцию. Между `pending` stage checkpoint и последующей записью выполняются извлечение и inference вне DB transaction. Каждый обработанный материал сохраняется индивидуально; завершённые материалы остаются после deadline/interruption.

Изменение содержимого или pipeline инвалидирует current moderation и очищает старый score, переводя row в `pending`. Изменение policy переводит решение в `needs_review` и закрывает current результат старой policy. `approved_records()` выбирает только активные строки с текущим `approved` и техническим processing status `success`. Rejected версии/результаты остаются в history. Score по subset критериев не трактуется как доказательство полного соответствия.

## Режимы доступа и инициализация v0.4.1

`eduagent db doctor` выполняет только чтение. Обычный `sync` не создаёт схему и таблицы: он требует `schema_state=compatible` и берёт PostgreSQL session advisory lock. Второй sync для того же schema завершится `StorageBusyError`; lock не удерживает транзакцию и автоматически освобождается при закрытии соединения/завершении процесса.

`eduagent db init` разрешено явно запускать только в пустой существующей схеме. Неизвестные/частичные таблицы, несовместимые типы/ключи и неизвестная `schema_versions` версия отвергаются без autoupgrade. Создание отсутствующей схемы запрещено по умолчанию; отдельно нужны `storage.allow_schema_create: true` и флаг `--create-schema`. Для существующей схемы с заранее созданными таблицами рабочему участнику достаточно USAGE и фактических SELECT/INSERT/UPDATE прав на таблицах; DDL не выполняется.

`db export/import` используют только полный versioned snapshot `eduagent-postgres-snapshot` со всеми таблицами, техническими digest, provenance, moderation и version records. Импорт делает транзакционный merge по существующим первичным ключам и не запускает LLM. Обычные analysis JSON без полного snapshot-контракта отвергаются, чтобы не выдумывать историю обработки.

## Установка и первичная настройка Windows PowerShell

Локальный PostgreSQL Server не обязателен на отборе: EduAgent подключается как клиент к предоставленной индивидуальной базе. Версия сервера, SSL и точные права конкурсной роли неизвестны. DSN храните только в переменной процесса/user environment или secret store, не в YAML/Git.

```powershell
# Выполняйте команды из корня распакованного проекта.
uv sync --extra documents --extra local-ai --extra asr --extra test --extra postgres
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db init --config configs\local.yaml
.\.venv\Scripts\eduagent.exe db status --config configs\local.yaml
```

Set `EDUAGENT_STORAGE_DSN` through the interactive secure password procedure in [POSTGRES_HOST_ACCEPTANCE.md](POSTGRES_HOST_ACCEPTANCE.md); do not paste a real password into the shell command/history. Use `db init` only after confirming that the schema is an empty schema assigned to EduAgent. To create a schema, set `storage.allow_schema_create: true` explicitly and pass `--create-schema`; this requires both database CREATE and is not the recommended participant setup. Existing compatible tables need no DDL from the client.

Для v0.4.1 Storage host acceptance не запускайте `sync` и не вызывайте LLM: PostgreSQL integration suite использует синтетические записи без model inference. Реальный source recheck, add/edit/move/delete и проверка пропуска инференса остаются отдельной incremental pipeline acceptance для D12 после Storage acceptance.

Schema compatibility is v1 and deliberately fail-closed. No destructive migration, database/role/extension provisioning, backup, or restore is performed. Snapshot export is an application-level portable snapshot, not a backup replacement.

## Принятые тесты и не закрытые проверки

Unit/regression suite выполняется на SQLite с `PRAGMA foreign_keys=ON` и проверяет актуальные 16 аналитических полей, версии, moderation evidence/freshness, source/material identity, partial scan, snapshot round-trip и mocked-boundary orchestration. Opt-in `tests/integration/test_postgres_host.py` проверяет реальный PostgreSQL только при явно заданном `EDUAGENT_TEST_POSTGRES_DSN`, причём database guard требует `eduagent_test`; без него тесты честно skipped. Ни SQLite, ни compile/CLI smoke не доказывают PostgreSQL schema translation, реальные grants, конкурентные процессы, SSL и crash recovery. До v0.5 требуется успешная host-приёмка по [POSTGRES_HOST_ACCEPTANCE.md](POSTGRES_HOST_ACCEPTANCE.md).
