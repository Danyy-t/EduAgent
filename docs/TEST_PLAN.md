# План проверки EduAgent

## Закрытые PostgreSQL gates v0.4 — host evidence 2026-12-12

Пользователь подтвердил и артефакты подтверждают: S01–S15 **15/15 passed**, 0 failed/blocked/not_run; 15 SQL-инвариантов passed с нулём нарушений. PostgreSQL 16.16, `eduagent_test`, restricted `eduagent_participant`, свежие `eduagent_inc_20261212_a04` и `eduagent_inc_dest_20261212_a04`, DML-only. Реальных Ollama запросов в acceptance runner: 0, как предусмотрено deterministic AI boundary. Артефакты: `results/incremental_host_acceptance/8fa47efc-0d89-4b82-8022-9df5b3865120.{json,scenarios.json,junit.xml}`.

Полный host pytest до стабилизации E2E: **186 passed, 1 ожидаемый skipped, 0 failed, 7 warnings за 35.71 с** (`results/final-v04-host-20261212-043332.junit.xml`). Единственный skip — `test_postgres_production_sync_incremental_s01_s12`, потому что opt-in отключили после успешного отдельного S01–S15 runner. Новейший sandbox suite после исправлений: **184 passed, 11 skipped, 0 failed, 7 warnings за 47.82 с**. Не повторять PostgreSQL acceptance или полный host suite без объективной причины; a04 схемы уже заполнены.

Реальный local-AI E2E a05 выполнен host и сохранён в `results/final_v04_e2e/20261212-050720/`: 1 материал success, 1 partial; поэтому это не pass, а диагностический baseline. Исправлены child-artifact provenance checks, проверка normative quotes, сохранение ambiguity и continuation безопасных partial checkpoints; targeted suite 67 passed. После исправлений требуется ровно один свежий host E2E на новой схеме a06 (a05 уже populated), при отключённой внешней сети. Текущий процесс не имеет DSN. См. host-команду и диагноз в [FINAL_V04_RELEASE_AUDIT.md](FINAL_V04_RELEASE_AUDIT.md).

Нагрузка a05: 11 запросов к Ollama (4 analysis, 5 moderation, оставшиеся 2 предположительно enrichment по разнице production-счётчиков), 9,006 prompt / 2,550 generated tokens, 334.717 с model HTTP из 341.766 с всего. Все ответы завершились `stop`; retries/truncation в сохранённых metrics не отмечены. В a06 фиксировать warm replay, per-material model calls, стадии, токены и cache hit/miss; это нужно для проверки инкрементального поведения, а не как гарантия скорости на конкурсном наборе.

## Финальный аудит v0.4 — результат 2026-12-12

Предыдущий локальный полный запуск: **176 passed, 11 skipped, 0 failed, 7 warnings за 41.96 с**; это исторический результат, заменённый текущим результатом stabilization выше. Пропуски отражали DSN/opt-in и ограничения sandbox. Compileall, offline lock check, example config validation, CLI/runner help и Windows PowerShell 5.1 helper smoke ранее прошли. Открытый gate описан выше: реальный E2E a05 был partial; требуется свежий a06.

## Historical v0.4.6 shared incremental replay before successful a04 host run

Host run `279251b5-1685-47e8-acad-75bb6776c1e2` фактически завершил S01–S05, упал в S06 из-за выбора Topic B по изменившемуся `topic`, заблокировал S07–S12, не запустил S14; S13/S15 прошли PostgreSQL. JSON distribution: 7 passed, 1 failed, 6 blocked, 1 not_run. `test_counts` включает contract test отдельно: 3 passed / 1 failed / 4 total; PostgreSQL S01–S12 test case failed.

Общая `_run_incremental_scenario_sequence` выполняет одни и те же сценарии S01–S12 и S14 как для PG host test, так и в локальной SQLite replay. Replay уже исполнил полный сценарий: 13/13 target scenarios passed, 17 source scans, 0 errors. Проверяются real repository methods, foreign keys, production `sync_sources`, typed AI doubles и одинаковые assertions. Единственные backend-specific различия — target preflight и отдельное хранилище S14. Это устраняет расхождение локальной копии тестовой логики с host suite.

Локальный report: `.pytest-tmp/v046-full-final/test_incremental_acceptance_s00/sqlite-scenario-replay.json`. S06 report подтверждает 1 changed/processed, 0 failed, 3 approved; stable Topic B material ID, source identity/membership, новая версия, moderation history и approved selection прошли assertions. Семантический topic изменился из-за порядка объединения содержимого, поэтому его нельзя использовать как постоянный selector.

Исторический раздел описывает репетицию до успешного a04 run. Финальный host acceptance `8fa47efc-0d89-4b82-8022-9df5b3865120` позднее прошёл S01–S15 и SQL-инварианты на свежих a04 схемах; повторять его не требуется и populated схемы не переиспользовать. Текущий независимый gate — только real-model E2E на новой свободной схеме a06.

Текущий полный локальный suite после E2E stabilization: **184 passed, 11 skipped, 0 failed, 7 warnings за 47.82 с**; targeted suite: **67 passed, 0 failed, 2 warnings за 7.34 с**. Пропуски полного suite: 6 host PostgreSQL tests, 1 incremental PG opt-in test и 4 FFmpeg/media tests в sandbox. Skips не считаются passed; это не host acceptance и не Ollama E2E.

## Windows PowerShell helper hotfix

The host helper preflight is a separate Python module; no multiline `python -c` remains. `tests/test_incremental_schema_helper.py` launches `powershell.exe` directly in `-SmokeTest` mode (when Windows PowerShell 5.1 exists) and verifies argv, SQL literal preservation, UTF-8 output under Unicode/space-containing paths, dollar-quote expansion, native exit-code handling, no-DSN rejection, and invalid-pair failure before DDL. It does not connect to PostgreSQL or invoke `psql`. This shell process may use `-ExecutionPolicy Bypass`; no global policy is changed. The host creation and acceptance commands remain separate.

## v0.4.4 acceptance corrections

The recorded host run `36e6731b-48b8-4129-a724-e52d0fd18894` is failed and immutable: S01 failed from a test-double contract mismatch (`MaterialAnalysisResult.metadata.source_ids`), S13 failed because a SQLAlchemy logical transaction indicator was mistaken for PostgreSQL server transaction state, and S15 passed. Fixes now include a local Pydantic fixture-contract regression, real production `write_result`, class-level repository moderation instrumentation, fail-fast provider-call counting, worker diagnostics over a Windows spawn-safe Pipe, and independent `pg_stat_activity` verification of the lock owner's idle state. Local tests do not establish PostgreSQL host acceptance; repeat on two fresh `a02` schemas using `scripts/prepare_incremental_schemas.ps1`, then run S01–S15 explicitly.

## v0.4.3 Complete Incremental PostgreSQL acceptance

The unified `scripts/run_incremental_acceptance.py` runs S01–S15. S01–S12 use actual production `sync_sources` orchestration and a real PostgreSQL repository with only costly AI operations replaced by deterministic typed test doubles. S14 exports a populated source schema and imports into a separate empty destination schema. S13/S15 are the existing real PostgreSQL process-lock/FK cases. Ollama must not be called; the test provider guard fails fast and reports zero real inference calls.

The host run requires a dedicated, newly provisioned `eduagent_inc_<suffix>` primary schema and `eduagent_inc_dest_<suffix>` destination schema in loopback database `eduagent_test`, login `eduagent_participant`, with all 13 tables owned by postgres and DML-only participant grants. Both data schemas must initially be empty. `EDUAGENT_INCREMENTAL_TEST_DSN` is explicit and never falls back to application storage DSN. Runner also requires `EDUAGENT_ALLOW_INCREMENTAL_PG=YES`. Complete PowerShell/SQL instructions are in [INCREMENTAL_HOST_ACCEPTANCE.md](INCREMENTAL_HOST_ACCEPTANCE.md).

Local verification: focused regression tests and full pytest run with `--basetemp .pytest-tmp`; use `compileall`, `uv lock --check --offline`, config validation, and CLI smoke checks. Real PG tests skip without the explicit host DSN. A skip is not acceptance. Host reports retain scenario-level expected/observed data, counts, timing, mock-call deltas, IDs/digests, SQL invariants, JSON, and JUnit. Overall status is `passed` only when S01–S15 and all invariants pass.

Known qualification: S12 verifies a controlled `KeyboardInterrupt` after a committed material checkpoint and resume. It is not a forced worker-process crash test. S13 tests repository advisory lock between processes, not process termination during the full production sync.

Local checks use unique basetemp:

```powershell
# Выполняйте команды из корня распакованного проекта.
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp\v043-local
.\.venv\Scripts\python.exe -m compileall -q src scripts tests
uv lock --check --offline --cache-dir .uv-cache-v043
```

Do not run `eduagent sync`, an LLM benchmark, or incremental acceptance against existing schema `eduagent` as part of this local verification.

## Historical local regression checkpoint before current acceptance work

Предыдущий полный запуск на Python 3.12.10 и существующем `.venv`:

- Ранее: `157 passed, 8 skipped`; промежуточный v0.4.3: `164 passed, 10 skipped` за 11.09 с. Текущий результат: **166 passed, 11 skipped, 0 failed, 7 warnings** за 11.32 с; подробности в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).
- В текущем запуске 7 PostgreSQL opt-in tests пропущены без DSN/explicit opt-in; ещё 4 media tests требуют FFmpeg/FFprobe в sandbox. Это не заявление об отсутствии FFmpeg на компьютере пользователя.
- Warnings: Typer/Click deprecation и SWIG/PyMuPDF deprecation; они не скрываются.
- PostgreSQL storage + sync targeted suite проверяет регрессии v0.4.1 на SQLite с включёнными внешними ключами; это не подтверждает настоящий PostgreSQL.
- `eduagent sync --help` и загрузка реального `configs/local.yaml` прошли. `config validate` отработал с success exit code.
- `uv lock --check --offline --cache-dir .uv-cache-v043`: passed; `compileall src scripts tests`: passed.

Повторить после изменений:

```powershell
# Выполняйте команды из корня распакованного проекта.
\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp\v041-tests
\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
\.venv\Scripts\eduagent.exe sync --help
```

`tests/test_sync_orchestration.py` использует SQLite, временную папку источника и mock boundaries только для enrichment/analysis. Он явно provision-ит тестовую SQLite schema до DML-only sync и проверяет повторный source scan, пропуск inference на неизменённом successful material, edit с новой version при сохранении `material_id`, а также недоступный root без ложной деактивации. Storage tests дополнительно проверяют canonical URI before digest move, порядок inventory, неоднозначное переименование, snapshot merge и generated rows. Они не доказывают интеграцию реального Ollama или PostgreSQL.

`tests/integration/test_postgres_host.py` — opt-in тесты настоящего PostgreSQL; основной обычный путь требует существующую `eduagent` schema. Unified runner передаёт отдельную `eduagent_inc_*` schema и explicit acceptance flag для сценариев S13/S15. Новые production sync S01–S12/S14 находятся в `tests/integration/test_postgres_incremental.py`; тесты не читают `EDUAGENT_STORAGE_DSN` и не удаляют данные.

## SQLite orchestration coverage (not PostgreSQL acceptance)

`tests/test_sync_orchestration.py` exercises the following against SQLite with mocked AI boundaries; it is not proof of actual PostgreSQL sync behavior.

Полный набор этапов для хоста описан в [INCREMENTAL_HOST_ACCEPTANCE.md](INCREMENTAL_HOST_ACCEPTANCE.md). Для повторного запуска нужен новый набор primary/destination schemas; существующие тестовые схемы runner не очищает.

## Риски достоверности критериев D8–D30

В [SCORING_MATRIX.md](SCORING_MATRIX.md) отдельно выставлены implementation, automatic tests, real integration, competition readiness. Прогон pytest не является оценкой конкурсных баллов. D10 остаётся partial; исторический v0.3.4 host v3 получил 1/6 совпадений решений на проверенной synthetic suite и принят только как ограниченная рабочая база. Конкурсные семантика, данные, методичка, время и форматы отчёта требуют отдельной оценки.

## Исторические проверки v0.3.4

Host v3 выполнен офлайн: все шесть записей получили технически валидный результат, но совпали с ожиданием решений только 1/6. На наборе были конфликтующие expected labels относительно `min_words=20`. Replay использовал moderation operation cache 24/24; 25 вызовов модели, 16,598 токенов, 399.62 с. Эти сведения остаются историческими и не служат доказательством D10 или производительности на i7-8700. Пользователь принял v0.3.4 как baseline с ограничениями.

## Export recovery and Education Engine regression checks

Current local regression covers: exporter lineage against the immutable real a06 snapshot; rejection of stale/wrong-version analyses; exact approved ID set and all 16 analytical columns; valid graph overlay only when complete stage evidence exists; rejection of arbitrary `previous_ids`/`next_ids`; graph edge construction and unmatched prerequisite evidence; SQLite transactionally materialized graph projections; generation draft schema and strict local-provider guard. Run `python -m pytest -v --basetemp .pytest-tmp\final-release` with the project `.venv`.

Host-only follow-up: execute the read-only `db export-approved` block in `FINAL_V04_RELEASE_AUDIT.md` against the existing a06 schema. Real generation inference, generated-material PostgreSQL persistence, graph persistence on PostgreSQL, disconnected-network validation, and qualification-device performance are not covered by the local suite.
