# EduAgent — состояние разработки

Обновлено: 2026-12-12.

## Актуальный статус — Full Host Acceptance Suite infrastructure

**Acceptance harness и независимый контрольный набор готовы для доступных локальных этапов. Полная host-приёмка не закрыта: live Ollama, PostgreSQL, incremental S01–S15, DB-backed education/generation E2E не запускались в sandbox.**

- Добавлены `scripts/run_full_acceptance.py`, `scripts/run_host_acceptance.ps1`, `scripts/generate_host_acceptance_dataset.py`, `tests/test_host_acceptance_suite.py` и [docs/HOST_ACCEPTANCE.md](HOST_ACCEPTANCE.md). Стадии ведут независимое состояние в `results/host_acceptance/<run_id>/`, сохраняют логи/JUnit/summary и поддерживают resume/retry.
- Набор на 2026-12-12: **29 логических материалов, 62 физических файла**. FFmpeg 9.1 действительно собрал MP4 H.264 + AAC из существующей человеческой русской WAV записи. Эталон хранится вне source root и не передаётся production-агентам.
- Реальная sandbox цепочка inventory → extract → group → prepare: **62/62 файлов**, 29 MaterialEnvelope, 80 рекурсивных узлов; 60 success, 1 partial (unsupported embedded object), 1 expected failed (повреждённый PDF); 16 таблиц, 48 media artifact references, все найденные файлы существуют. Повторный extraction: 60 cache hits / 2 miss; успешные исходы переиспользованы, неполный/failed результат не принят за cache hit.
- Полный pytest этой ревизии: **221 passed, 7 skipped, 0 failed, 7 warnings** из 228 тестов. Skip причины сохранены: 6 тестов требуют `EDUAGENT_TEST_POSTGRES_DSN`, 1 — incremental acceptance opt-in. FFmpeg/video tests не skipped.
- Preflight в acceptance-run подтвердил Python 3.12.10, документные и AI/DB библиотеки, Faster Whisper/PyAV, FFmpeg/FFprobe 9.1, Tesseract 5.4 и `eng/rus/osd`, локальные файлы Whisper Base, `uv lock --check --offline`, `uv pip check`, `compileall` и строгую проверку YAML.
- Текущий suite run: [ACCEPTANCE_REPORT.md](../results/host_acceptance/20261212_host_acceptance_delivery/ACCEPTANCE_REPORT.md), [pytest_summary.json](../results/host_acceptance/20261212_host_acceptance_delivery/pytest_summary.json), [extraction_benchmark.json](../results/host_acceptance/20261212_host_acceptance_delivery/extraction_benchmark.json), [dataset_manifest.json](../results/host_acceptance/20261212_host_acceptance_delivery/dataset_manifest.json).
- Live Ollama doctor был предпринят отдельно: локальный GET /api/version получил WinError 10013 от sandbox; модель не вызвана. OCR/ASR inference quality не запускались. PostgreSQL test DSN отсутствует. Ни production DSN, ни конкурсная БД не подключались. Подробность: results/host_acceptance/20261212_ollama_probe/ai_doctor_live.stderr.log; это ограничение host evidence, не утверждение о дефекте приложения.
- Автоматизированный полный PG sync → feature/graph/gaps → explicit user-selected real generation → moderation/export ещё не реализован как acceptance-stage. Synthetic ground-truth metrics для feature/graph/gaps, полная fingerprint matrix и scoring report D8–D30 помечаются `NOT_IMPLEMENTED`/`REVIEW_REQUIRED`; D21–D23 и D29–D30 не подтверждены.
- Обнаружены и исправлены ошибки harness до acceptance: строгая конфигурация не имеет `source.grouping_depth`; ffprobe/ffmpeg должны быть включены в фактическую конфигурацию extract; PDF fixture требовал Unicode font; проверка Markdown/PDF whitespace нормализована; FFmpeg version check использует `-version`; uv subprocess кэш направлен в проектный `.uv-cache-check`.
- **Review archive не пересобирался.**

## История архитектурной стабилизации Module A

### Состояние на этой контрольной точке

**Код стабилизирован на локальном наборе; повторная host-приёмка PostgreSQL и реальный Ollama E2E в этой среде недоступны. Новые изменения не меняют исторический a06 и не подтверждают конкурсный балл.**

### Выполнено в текущем цикле

- **P0 moderation freshness:** смена активной методики теперь обновляет указатель политики транзакционно, сохраняет digest последней реально оценённой версии материала до планирования и инвалидирует решения. `prepare_materials()` видит policy mismatch как moderation-only work, не требует повторного анализа. `approved_records()` использует активную политику, актуальные content/policy digests и успешные стадии. `store_analysis()` и `store_moderation()` запрещают запись результата, вычисленного для устаревшего материала/политики.
- Все обнаруженные stale материалы планируются и инвалидируются одной короткой транзакцией до inference. Незавершённый результат после сбоя возобновляется как `changed`, даже если входные digests уже совпадают. История версий и решений сохраняется.
- При неполной inventory источники не деактивируются. Проверяется отдельная методика; только материалы, чьи наблюдаемые байты изменились или лежат под недоступным путём, переводятся в `stale/needs_review`. Здоровые корни и одобренные материалы не снимаются из-за постороннего отсутствующего корня.
- **Stage fingerprints:** extraction, enrichment, analysis и moderation имеют отдельные fingerprints, учитывающие используемые конфигурации, extractor/grouping/algorithm versions, SHA-256 используемых prompt-файлов, Pydantic schema, настройки инференса и фактические model digests. Неизвестный model digest делает соответствующую AI-идентичность неповторно-кэшируемой на запуск. Смена только moderation policy/prompt сохраняет результат анализа; изменения extraction/enrichment/analysis инвалидируют зависимые стадии.
- **D9:** классификация subject отличает явное упоминание, семантически обоснованный вывод, неоднозначность и нехватку данных. Отсутствие буквального названия дисциплины само по себе не приводит к `unknown`; семантический вывод требует source evidence и ручной проверки. Слабая лексическая поддержка аннотации вызывает extractive fallback либо явное предупреждение о ручной проверке, без подмены technical success.
- **D18/D19/D25:** реализованы потоковые LOFO + описательная Pearson-корреляция с отдельно рассчитанным сходством содержимого и ограничениями зависимости; исследовательский граф всех текущих статусов и рекомендуемый граф только approved; prerequisite evidence, неоднозначности, self-loops и SCC-циклы выделяются, неподтверждённые рёбра не входят в рекомендуемый DAG. При persistence проверяются IDs, дубликаты рёбер, взаимная проекция `previous_ids`/`next_ids`, актуальность входного digest и ацикличность recommended graph. Gap proposals группируются по subject + normalized topic, включают evidence и требуют выбора пользователя.
- **D26/D27:** существующий локальный workflow сохраняет generated-кандидаты и фактическое решение модерации; одинаковые точные user selections по умолчанию получают стабильный request identity. Явный новый `request_id` создаёт отдельный запрос. Реального generated-result с Ollama/PostgreSQL в этой ревизии нет, поэтому D27 не подтверждён.
- **D10:** fail-closed сохранён; противоречие между status и applicability нормализуется в неопределённость. Score по проверенным критериям не считается полным соответствием.
- **P2:** JUnit parser поддерживает `testsuite` и вложенный `testsuites`, агрегирует только листовые suite и валидирует totals. Ошибочные/отсутствующие отчёты остаются `invalid_report`/`unavailable`, не превращаются в нули.

### Предыдущая sandbox-проверка до host acceptance harness

- Полный локальный pytest: **215 passed, 11 skipped, 0 failed, 7 warnings** (226 collected, 19.13 с). Фактический JUnit: [pytest.junit.xml](../results/stabilization_20261212/pytest.junit.xml); сводка фактического запуска: [pytest_summary.json](../results/stabilization_20261212/pytest_summary.json); сводка: [verification_summary.json](../demo/results/verification_summary.json).
- Отдельный targeted-набор P0/P1: **106 passed, 2 warnings** до последнего полного прогона.
- Общий сценарий incremental S01–S12/S14 на SQLite replay: passed; это не является PostgreSQL dialect/permissions/concurrency acceptance.
- `uv lock --check --offline`: прошёл с `UV_CACHE_DIR=.uv-cache-check`; `uv pip check --python .venv\Scripts\python.exe`: 59 packages compatible; `compileall src scripts tests`: прошёл.
- Все четыре YAML конфигурации прошли `config validate`; `doctor --config configs/local.yaml` завершился успешно, сообщил опционально недоступные в sandbox Tesseract/ASR и показал свободное место.
- `ai doctor` не смог подключиться к `127.0.0.1:11434` из-за sandbox `WinError 10013`. `db doctor` безопасно отказал: `EDUAGENT_STORAGE_DSN` отсутствует. `EDUAGENT_TEST_POSTGRES_DSN` отсутствует; 6 host PostgreSQL тестов и opt-in incremental host acceptance пропущены.
- FFmpeg/FFprobe и Tesseract не обнаруживаются из sandbox PATH. Это ограничение текущей среды; пользователь ранее подтвердил их установку на host. 4 media/video checks пропущены из-за этого. Ollama/Qwen и фактические model outputs здесь не проверялись.

### Статус критериев и границы

- Module A содержит 18 оцениваемых аспектов D8–D30 на 22 балла; наличие кода и число pytest не являются конкурсным баллом.
- D11/D12 PostgreSQL host evidence из исторического v0.4 сохранено, но после текущих изменений текущий код требует повторной host-валидации. SQLite replay не подменяет её.
- D18/D19/D25 имеют unit/SQLite regression coverage; сохранённого representative current dataset report и host PostgreSQL graph export нет.
- D21–D23 и конкурсный D29/D30 отчёт остаются частично/не реализованными, см. [SCORING_MATRIX.md](SCORING_MATRIX.md).
- Никакой destructive PostgreSQL операции не запускалось. Существующий host snapshot/export и a06 не перезаписывались.
- Подготовлен новый [review archive](../EduAgent_Review_20261212.zip) с [SHA-256](../EduAgent_Review_20261212.zip.sha256); предыдущий `EduAgent_Review.zip` оставлен без изменений. Архив прошёл CRC и извлечение в Unicode-путь; `.venv`, модели, `.env`, host snapshots и host-derived медиа-результаты исключены.

### Host-проверки, остающиеся после локальной стабилизации

В обычном Windows PowerShell, с существующим `.venv` и без вывода секретов:

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
$env:UV_CACHE_DIR = '.uv-cache-check'
uv lock --check --offline
uv pip check --python .venv\Scripts\python.exe
.\.venv\Scripts\python.exe -m eduagent.cli ai doctor --config configs/local.yaml
.\.venv\Scripts\python.exe -m eduagent.cli db doctor --config configs/local.yaml
```

Перед live PostgreSQL suite укажите только специально выделенный тестовый DSN `EDUAGENT_TEST_POSTGRES_DSN` (target guard требует `eduagent_test`); никогда не используйте конкурсную БД для acceptance или destructive checks. Ollama E2E запускается отдельно и не выполняется PostgreSQL acceptance runner.

Исторические результаты ниже сохранены как история и не объявляются проверкой текущей ревизии.

## Исторический статус — v0.4.6 Stable Identity Acceptance Fix and Scenario Replay

**Одна общая сценарная последовательность S01–S12 и S14 теперь исполняется на PostgreSQL и SQLite. Локальный replay прошёл; host acceptance всё ещё открыта. v0.5 не начат.**

Третий host run `279251b5-1685-47e8-acad-75bb6776c1e2` использовал `eduagent_inc_20261212_a03` и `eduagent_inc_dest_20261212_a03`. Helper создал 26 таблиц, подтвердил владельца `postgres` и DML-only permissions. Из JSON подтверждено распределение: **7 сценариев passed (S01–S05, S13, S15), S06 failed, S07–S12 blocked, S14 not_run**. Общий `test_counts` включает отдельный локальный contract test: 3 passed, 1 failed, 0 skipped, 4 total; PostgreSQL сценарий S01–S12 дал 1 failed, 0 passed. S13 passed (2.96 с), S15 passed (0.94 с); overall failed, exit 1.

S06 упал в выборе Topic B через изменяемое `topic.startswith("Классификация")`. Сохранённые файлы после копирования показывают, что повторный sync был `success`: 6 файлов, 1 изменённый и обработанный материал, 0 failures, 3 approved decisions. Topic B сохранил `material_id` `1ee90202-f1db-491e-a7ef-daf4e9039116` и прежний folder group key; первая строка содержимого после лексически раннего файла стала текстом worksheet, поэтому topic изменился. В acceptance query не было topic-match, что и вызвало `StopIteration`. Это дефект выбора записи в acceptance-тесте; доказательств дефекта production identity resolution или moderation в run нет. Persistent source identity оригинала и копии проверены в общей SQLite репетиции; PostgreSQL их повторная проверка ожидает нового host run.

Из acceptance suite убраны повторные semantic lookups уже известных материалов: после S01 сохраняется соответствие group key → persistent `material_id`; S04 и S06 используют его. Сценарий S06 проверяет отдельно ID материала, исходный URI/source identity, новую identity копии, реальные active source links, стабильность membership, новую версию, сохранение moderation history и актуальное присутствие в approved selection. При отсутствии ожидаемой записи теперь формируется содержательная ошибка с current material, membership, aliases, versions, moderation results и run summary. Проверки moderation S04/S10 ограничены наблюдениями именно текущего сценария.

Главная регрессия — **общая функция acceptance-сценариев** с одинаковыми fixtures, typed AI doubles, реальными production `sync_sources` вызовами и assertions; backend-specific ветка нужна только для PostgreSQL preflight S14 против отдельного SQLite-файла. Replay прошёл: **S01–S12 и S14 — все passed, 17 source scans, 0 errors**. Артефакт: `.pytest-tmp/v046-full-final/test_incremental_acceptance_s00/sqlite-scenario-replay.json`. В S06 SQLite replay: 1 changed/processed, 0 failed, 3 approved; число логических материалов осталось 3, версия Topic B увеличилась на 1, источников стало 3, сохранены 2 moderation history rows, Topic B остался в approved selection.

S14 snapshot assertions выполняются тем же кодом для PostgreSQL и SQLite: сравнение всех таблиц, повторный idempotent import и отказ от несовместимой schema version без мутаций. SQLite не подтверждает privileges, PostgreSQL dialect/transactions, schema-level isolation или concurrency.

Полный локальный pytest после изменений: **176 passed, 11 skipped, 0 failed, 7 warnings за 37.39 с**. Пропуски: 6 host PostgreSQL storage, 1 opt-in incremental PostgreSQL, 1 DOCX/PPTX video, 3 media tests. Дополнительно прошли compileall, offline `uv lock --check`, `config validate --config configs/example.yaml`, CLI help и runner help. FFmpeg tests пропущены только из-за sandbox PATH/fixtures; это не подтверждает неисправность FFmpeg на host. Следующий host runner должен использовать новые пустые схемы, например `20261212_a04`; схемы `a01`–`a03` и их отчёты не изменять.

## v0.4.4 Windows PowerShell helper hotfix

Подтверждена причина первоначального preflight SyntaxError: helper передавал многострочную Python-программу как аргумент `python.exe -c`; Windows PowerShell 5.1/legacy native argument marshalling повредил вложенные кавычки SQL (`text("SELECT ...")` дошёл как `text(SELECT ...)`). Удалён `python -c`: preflight вынесен в `scripts/check_incremental_target.py`, получает только имена схем аргументами, а test DSN — только из `EDUAGENT_TEST_POSTGRES_DSN`.

Добавлен `-SmokeTest`: он запускает реальный внешний Python процесс, проверяет Unicode и пробелы в argv/path, SQL literals, PowerShell here-string dollar quoting, коды возврата, контролируемый отказ без DSN и негативную проверку до любого вызова psql. Никакого подключения к БД и DDL в smoke режиме нет. Проверено именно `powershell.exe` **5.1.26100.9711**; для запуска использован `-ExecutionPolicy Bypass` только у дочернего процесса PowerShell, глобальная Execution Policy не изменялась. Helper использует UTF-8 без BOM для .sql файлов и `psql -v ON_ERROR_STOP=1 -f <файл>`.

## v0.4.4 — исправления перед повторной Incremental Host Acceptance

**Реализация acceptance fixes готова к повторной проверке; v0.4.4 не принята без полного успешного host runner S01–S15.** Исторический run `36e6731b-48b8-4129-a724-e52d0fd18894` сохранён без изменений: S01 failed, S02–S12 blocked, S13 failed, S14 not_run, S15 passed; overall failed, exit code 1. В JSON итог тестов: 1 passed, 2 failed, 0 skipped.

- Подтверждённая причина S01 — test fixture вызывал отсутствующий `MaterialAnalysisResult.source_ids`; согласно production Pydantic contract список находится в `MaterialAnalysisResult.metadata.source_ids`. Production `sync_sources` не требует изменения по этой причине. Исправлен fixture и добавлена быстрая контрактная проверка.
- Подтверждённая причина S13 — worker проверял `SQLAlchemy Connection.in_transaction()` после SELECT на соединении AUTOCOMMIT. Это SQLAlchemy logical autobegin state, а не наблюдение фактической транзакции PostgreSQL. Исправление проверяет backend PID в `pg_stat_activity` независимым соединением во время удержания session-level advisory lock. Windows spawn worker передаёт стадии и исключения через Pipe, чтобы ошибка не маскировалась timeout.
- Удалена ненужная подмена `write_result`; используется настоящий exporter в уникальном `tmp_path`. Moderation instrumentation установлена на метод класса repository, который фактически создаёт `sync_sources`. Fail-fast provider guard теперь считает попытки.
- Диагностика неуспешного S01 включает run ID/status/counts, ошибки обработки, material IDs и ошибки стадий. Runner сохраняет безопасный текст JUnit ошибок в JSON; DSN/пароль redacted.
- Добавлен `scripts/prepare_incremental_schemas.ps1` для двух новых схем с обязательным суффиксом вида `YYYYMMDD_a02`: проверка loopback БД/роли, refusal существующих имён, DDL только по новым схемам, init ограниченной ролью, проверка 26 таблиц, точечное владение `postgres`, возврат DML-only и `db doctor`. Runner запускается пользователем отдельной командой.
- Миграция не требуется: ожидаемые изменения затрагивают тесты, acceptance runner, helper и документацию, не ORM-схему или schema version 1.
- В sandbox отсутствует host DSN; S01–S15 после исправлений не исполнялись на PostgreSQL. S15 остаётся подтверждённым только как успешная часть исторического run.

## Статус на момент завершения v0.4.4

**v0.4.4 Incremental PostgreSQL Host Acceptance Fix — исправлены подтверждённые fixture/measurement дефекты; требуется полный повторный запуск S01–S15 на PostgreSQL host в двух новых схемах. v0.5 не начат.** Sandbox не имеет host DSN, поэтому повторная host-проверка не заявляется как выполненная.

История v0.4.2 на настоящем PostgreSQL: первая попытка **2 passed, 2 failed, 0 skipped / 1.38 с**; после исправлений фаза A **4 passed / 1.28 с**, фаза B **4 passed / 1.52 с**, полный host pytest **165 passed, 0 failed, 0 skipped, 7 warnings / 12.11 с**, exit code 0. Пользователь сообщил DML-only права, 13 объектов-владельцев `postgres`, схему v1 compatible и успешный повторный init. Эти результаты принимают PostgreSQL Storage; они не являются incremental sync acceptance. Первоначальные 2 failure сохранены как история.

v0.3.4 принят пользователем как рабочая базовая реализация с ограничениями. D10 остаётся частичным. Полный модуль А — 22 балла, критерии D8–D30; формулировка отборочного задания неизвестна и в production-код не заложена. Инфраструктурные даты 2026 года; Windows 10/i7-8700/32 ГБ RAM — только планировочный ориентир.

## Историческая фиксация: реализация v0.4

- Таблица `materials` зеркалирует текущую Pydantic-модель `AnalyticalRecord` ровно по 16 полям. Значения статуса `pending`, `approved`, `rejected` и `needs_review` сохраняются без нормализации друг в друга.
- Технические метаданные отделены в таблицы processing, versions, sources, provenance/coverage, run/stage history, policy и criterion-level moderation evidence.
- Stable source identity и logical material identity отделены от SHA-256 конкретной версии. Повторное обнаружение одного файла после переименования/перемещения связывается только при однозначном совпадении; неоднозначные дубликаты остаются разными. Семантическое объединение не используется.
- `eduagent sync` повторно сканирует источники, запускает существующие inventory/extraction/grouping/enrichment/analysis/moderation компоненты, пишет материал транзакционно и сохраняет run/stage checkpoints. Дорогой анализ пропускается для неизменившегося успешного результата; partial сохраняется, но не считается полным cache hit.
- Удаление подтверждается только после безошибочного inventory всех roots. Временно недоступная папка не превращает прежние материалы в deleted/inactive; неполный scan возвращает partial и позволяет повторить проверку позже.
- Старое approve становится pending после изменения содержимого/processing pipeline и needs_review при изменении методической политики. Текущие approved-записи для downstream выборки отделяются от отклонённых/неразрешённых; исторические версии и moderation results не удаляются.
- Установлены `SQLAlchemy 2.0.59`, `psycopg 3.3.10`, `psycopg-binary 3.3.10`; `uv.lock` обновлён, все прежние extras восстановлены вместе с `postgres`.
- SQLite regression tests включают внешние ключи. Найдены и исправлены ранняя привязка источника до записи аналитической строки и flush порядка moderation/criterion. Добавлена версия схемы; неизвестная версия отклоняется явно.
- PostgreSQL repository: `schema_state()` read-only проверяет полный набор таблиц, колонки, type families, nullability, primary keys, foreign keys, unique constraints и marker v1. `initialize()` различает пустую/совместимую/несовместимую структуру, не меняет чужие или частичные таблицы; отсутствующая schema создаётся только явным разрешением. `sync` теперь использует `require_initialized()` вместо скрытого `initialize()`.
- `db doctor.role_memberships` теперь означает эффективные прямые/косвенные членства в других ролях, исключая текущую login role, которую PostgreSQL `pg_has_role(..., 'MEMBER')` также считает членством в самой себе. Effective privilege checks не менялись.
- Реализованы `eduagent db doctor`, `db init [--create-schema]`, `db status`, `db export`, `db import`. Doctor сообщает effective DB/schema/table grants, роль и memberships; не выполняет DDL/DML и не вызывает LLM. Snapshot import требует полный schema-versioned формат и транзакционно merge-ит уже существующие технические записи без инференса.
- Источники разрешаются в две фазы: сначала все canonical URI, затем только однозначные exact SHA-256 moves по полному scan. При неполном scan rename/deletion inference отключены; найденный материал не перезаписывает неполный набор member identities. Generated records не деактивируются filesystem inventory.
- Методический путь вычисляется один раз и используется как для inventory/extraction exclusion, так и для policy loading. CLI override имеет приоритет над YAML; relative override разрешается относительно CWD, relative YAML — конфигурационного каталога.
- PostgreSQL sync защищён session advisory lock по схеме: второй writer получает понятную busy-ошибку, соединение lock не держит транзакцию во время inference; закрытие процесса/соединения освобождает lock. `db init` также сериализован этим lock.
- Исправлен аварийный lock path: при неопределённом результате lock/unlock соединение invalidated до возврата в pool; прерывание между захватом lock и стартом run также освобождает соединение. Реальная PG-проверка этого поведения ещё ожидается.
- Добавлены opt-in реальные PostgreSQL tests, активируемые только `EDUAGENT_TEST_POSTGRES_DSN`, с жёсткой проверкой точной БД `eduagent_test` и схемы `eduagent`. Рабочий `EDUAGENT_STORAGE_DSN` тестами не читается. Полная инструкция ограниченной роли находится в `docs/POSTGRES_HOST_ACCEPTANCE.md`.
- PostgreSQL negative fixture checks проверяют Psycopg SQLSTATE `23505` и имя `uq_material_content_version` для unique violation, а также `23514` и `ck_processing_run_status` для CHECK violation. Недопустимый run использует UUID длиной 36; production-типы/схема не менялись.
- v0.4.2 host outcomes подтверждены пользователем: фазы A/B и полный host suite выше. Текущий Codex sandbox не имеет DSN и не повторял эти host tests.
- v0.4.3 `scripts/run_incremental_acceptance.py` fail-closed проверяет отдельно primary и destination schema; запрещены fallback на `EDUAGENT_STORAGE_DSN`, небезопасный host/database/user, привилегированная роль, дополнительные memberships, CREATE во время теста, неправильные owners, не-DML права и непустые data tables.
- S01–S12 и S14 исполняются одним production `sync_sources` scenario test в PostgreSQL; подменяются только enrichment, analysis, policy extraction и moderation typed deterministic doubles. Provider guard запрещает случайный Ollama запрос; реальный inference count должен быть 0. S09 включает два разных DOCX с общим вложенным изображением и неполное сканирование. S14 сравнивает содержимое всех snapshot tables в отдельной destination-схеме.
- S13 worker теперь передаёт диагностику через multiprocessing Pipe; независимое соединение проверяет server-side idle state в `pg_stat_activity` при удерживаемой session lock. S15 сохраняет проверку FK SQLSTATE `23503`. S12 остаётся управляемым `KeyboardInterrupt` и resume, не принудительным crash recovery.
- При подготовке host scenario исправлен production-дефект: `sync_sources` использовал несуществующее `EnrichedMaterial.coverage`; теперь используется `artifact_coverage`. Также исправлен partial inventory hazard: при неполном scan sync сохраняет диагностику и `partial` run, но прекращает identity resolution, deactivation и запись усечённого membership.

## Исторические проверки предыдущего цикла — v0.4.4

- Runner guard, incremental unit regressions и storage unit suite: **28 passed**.
- Полный pytest после v0.4.4 fixes: **170 passed, 11 skipped, 0 failed, 7 warnings / 14.78 с**. 7 skips — opt-in PostgreSQL host tests без DSN; 4 — FFmpeg/FFprobe недоступны в sandbox. Warnings: Typer/Click и SWIG/PyMuPDF deprecation.
- Targeted acceptance/fixture tests: **9 passed, 7 skipped** (skip — реальные PostgreSQL integration tests без DSN). Дополнительно PowerShell helper синтаксически разобран, `compileall`, `uv lock --check --offline --cache-dir .uv-cache-v044`, `config validate --config configs/example.yaml`, EduAgent CLI help и runner `--help` завершились с exit 0.
- В sandbox отсутствует PostgreSQL DSN; host runner после исправлений не запускался. Сценарий повторной подготовки новых `a02` схем описан в `INCREMENTAL_HOST_ACCEPTANCE.md` и автоматизирован в `scripts/prepare_incremental_schemas.ps1`. PostgreSQL Storage v0.4.2 ранее принята пользователем; первый incremental run v0.4.3 остаётся failed, D12 не принят.
- SQLite sync smoke с подменёнными только enrichment/analysis границами: первый запуск создал логическую запись, повторно просканировал один источник и пропустил inference, редактирование создало вторую версию при сохранении того же `material_id`. Это не доказательство работы PostgreSQL и не реальная проверка LLM.
- Реальная `eduagent sync` с Ollama намеренно не запускалась: потребовалась бы БД и повторный локальный inference. Никакие синтетические записи не выдаются за результат реальной модели.

## Текущая конфигурация и команды

Рабочая конфигурация: `configs/local.yaml`; PostgreSQL DSN только в `EDUAGENT_INCREMENTAL_TEST_DSN` для проверочного профиля (в приложении конфигурация указывает имя переменной, не секрет). Проверено: строгая загрузка `configs/local.yaml`, offline uv lock check, CLI help. Полный PostgreSQL acceptance и full E2E повторно не запускаются.

Read-only экспорт ранее сохранённого a06 состояния — инструкции в [FINAL_V04_RELEASE_AUDIT.md](FINAL_V04_RELEASE_AUDIT.md). Образовательные команды: `eduagent education features|graph|gaps|generate`; генерация требует настроенного локального Ollama, а graph persistence требует уже принятой схемы PostgreSQL. Не выполняйте `db init` для существующей схемы в рамках этого финального экспорта.

```powershell
# Выполняйте команды из корня распакованного проекта.
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe education --help
.\.venv\Scripts\eduagent.exe db export-approved --help
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp\final-verified
```

Схема PostgreSQL — v1 без автоматических migration upgrades. Используйте [POSTGRES_SCHEMA.md](POSTGRES_SCHEMA.md) и [SCORING_MATRIX.md](SCORING_MATRIX.md) для схемы и покрытия.

## История

- **v0.3.4 Methodological Moderation** — принят как рабочая основа с ограничениями. Host v3 офлайн benchmark обработал шесть материалов без технических ошибок, но решения совпали с ожиданиями только 1/6; это ограничивает заявляемую готовность D10. `needs_review`, applicability и per-criterion evidence сохранены.
- **v0.3.3 Material Analysis** — принят пользователем; benchmark v2: три результата, subject literals 3/3 и topic literals 2/3. Эти метрики не являются полной экспертной проверкой.
- **v0.3.2 Multimedia Understanding** — пользователь подтвердил host OCR/ASR/Vision работу локальных компонентов.
- **v0.3.1 Local AI Foundation** — локальная Ollama, Qwen3.5:4b и запрет платных/облачных API приняты.
- **v0.2.7 Extraction Stabilization** — рекурсивное извлечение и кэширование приняты пользователем.
- **v0.1.1 Core Validation** — ядро и CLI приняты пользователем.

## Актуальный backlog

- Повторить безопасную PostgreSQL host-приёмку текущих moderation freshness/fingerprint изменений в отдельной разрешённой DML-only схеме.
- Выполнить offline Ollama E2E и экспертно проверить обновлённые поля analysis/moderation; real generated-material E2E с PostgreSQL также остаётся неподтверждённым.
- Проверить graph persistence на PostgreSQL; сформировать representative D18/D19/D25 отчёты из согласованного dataset.
- Реализовать D21–D23 статистические профили и довести D29–D30 отчётность; UI и аварийный process-crash recovery остаются будущей работой.
- Подготовить migration policy для будущих версий schema v1.
- Scene detection, pHash, редкие форматы, GPU и строгая pre-write disk quota остаются вне текущего цикла. Ограничение на обработку в пределах 120 минут отменено; deadline/checkpoint сохранены для отказоустойчивости.
