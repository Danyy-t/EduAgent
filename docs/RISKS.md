# Риски и технический backlog

## Риски текущего v0.4.x

| Риск | Последствие | Текущая мера / резерв |
|---|---|---|
| Storage acceptance не эквивалентна реальному model E2E | PostgreSQL repository и детерминированный sync acceptance могут пройти при ошибках реальной модели | v0.4.2 Storage и финальный v0.4.6 S01–S15 host run подтверждены; deterministic runner сделал 0 реальных Ollama calls. Реальный E2E a05 дал 1 success и 1 partial; кодовые фиксы проверены regression suite. Нужен свежий real-model E2E a06. Не запускать sync в исторической `eduagent` схеме |
| Схема v1 использует `create_all`, но не миграционный framework | Изменение ORM моделей не изменит автоматически созданные ранее таблицы | Schema version fail-closed; до production обновления делать backup и готовить явную migration/Alembic policy. Сейчас автоматический migration не заявлен |
| Process crash между стадиями | Stage остаётся pending, некоторые промежуточные outputs могут не достичь следующего checkpoint | Run/stage history, атомарные файлы и extraction/enrichment/AI caches + resumable analysis уменьшают повторы. Проверить принудительный crash в host acceptance; универсальный stage-level recovery не гарантируется |
| Ошибка PostgreSQL во время одного источника | Материал не будет записан, другие могут продолжить только при локальной обработке/перезапуске | Короткая транзакция на каждый материал; обработанные записи сохраняются; DB failures логируются без открытия долгой транзакции |
| Недоступный root может выглядеть как удалённый набор | Случайная деактивация материалов и потеря их из active selection | Удаление выполняется только после безошибочной полной проверки roots; partial inventory оставляет прежние записи active |
| Логическая идентичность источника неоднозначна после rename/move | Слияние разных материалов или дубли | Exact URI приоритетен; fallback только на уникальное совпадение digest; ambiguity создаёт новую identity. Семантическое слияние запрещено |
| Folder grouping key зависит от исходного root | Изменение расположения набора может менять group key | При перемещении logical material сохраняется только при точном полном source membership; grouping mode не смешивается |
| Изменение pipeline параметров инвалидирует обработку | Повторный запуск требует повторно проверить стадии | Pipeline digest явно учитывается; внутренние stage caches могут вернуть имеющийся результат без inference. Оценивать calls по run summary |
| Partial result может быть неполным для downstream use | Нельзя выдавать incomplete record как полноценно обработанный | Partial сохраняется, но `has_current` не засчитывает его complete hit; moderation approval invalidируется на обновлении |
| Старый moderation approval после content/policy update | Устаревший материал может попасть в образовательную выборку | Content/pipeline change → pending; policy change → needs_review; старые moderation result сохраняются, но помечаются не текущими |
| Критерий D10 и качество локальной малой модели | Некорректный approve/reject и риск методической ошибки | D10 открыт как partial; host v3 benchmark решения совпали только 1/6. Сохранять evidence/coverage, default review при неполноте, обеспечить человеческую проверку конкурсной методички |
| Двухчасовой deadline не прерывает уже выполняющийся model call | Операция может завершиться после общего бюджета | Deadline предотвращает запуск новых стадий/материалов и checkpoint-ит pending; hard cancellation процесса Ollama/LLM не обещается |
| CPU/локальный inference доминирует время E2E | На большем наборе материалов обработки может не хватить в 120 минут | a05: 334.717 из 341.766 с было в Ollama HTTP (~97.9%), 11 calls на 2 материала; это один малый host workload, не прогноз масштабирования. Сначала измерить warm replay/calls на a06; не объединять стадии без доказательства сохранения качества и provenance |
| PostgreSQL DSN содержит секрет | Утечка пароля в конфигурацию/лог | Читать из env; DSN не логировать, не сохранять в reports и не коммитить. Host acceptance включает проверку stdout/stderr и json logs |
| SQLite regression может создать ложное чувство готовности PostgreSQL | Отличия типов, schema, concurrency, permissions и dialect незамечены | Тесты SQLite включают FK и проверяют прикладную логику; явно не считать их PostgreSQL integration; обязательна настоящая host-приёмка |
| У пользователя нет DDL в целевой схеме | Первичная инициализация таблиц не разрешена | Сначала `db doctor`; администратор заранее provision-ит совместимые таблицы и выдаёт DML-права. `sync` не выполняет DDL |
| Конкурентный sync | Переплетение последовательностей read-before-write или дубли checkpoint | PostgreSQL session advisory lock на schema; вторая запись получает явную busy-ошибку; транзакции не держатся на время инференса. Требует реальной проверки PG |
| Частичный inventory | Исчезнувшая из-за ошибки часть группы может быть ошибочно принята за удалённый источник | При ошибках scan source/material identities не деактивируются и digest move не выполняется; проверены регрессионно на SQLite, нужна host проверка |
| Импорт неполного snapshot | Утраченная provenance/version/moderation history при переносе | `db import` принимает только полный версионированный snapshot всех таблиц; аналитические JSON отклоняются |
| Случайное применение PostgreSQL тестов к рабочей БД | Тестовые DML повредят реальные данные | Storage suite использует `EDUAGENT_TEST_POSTGRES_DSN` с фиксированной схемой; incremental runner требует отдельную `EDUAGENT_INCREMENTAL_TEST_DSN`, schema `eduagent_inc_*`, loopback `eduagent_test`, явный opt-in и пустые data tables; строки не очищаются |
| Incremental acceptance на существующей schema | Полный inventory scan мог бы деактивировать исторические test materials | Runner требует отдельную `eduagent_inc_*` схему, отдельный `EDUAGENT_INCREMENTAL_TEST_DSN`, явный opt-in и пустые data tables; существующую `eduagent` схему не использует |
| Успешный детерминированный PostgreSQL acceptance может быть ошибочно принят за доказательство качества реальной модели | Host suite проверяет хранилище и production sync, но заменяет costly AI boundaries на typed doubles | Финальный host run `8fa47efc-0d89-4b82-8022-9df5b3865120` прошёл S01–S15, 15 SQL-инвариантов; реальные Ollama calls = 0 по дизайну. D11/D12 технические gates закрыты, но требуется отдельный local-model E2E для оценки аналитики и модерации |
| Topic и другое семантическое содержание меняются после добавления или переупорядочения источников | Тест может найти не ту запись или ошибочно объявить отсутствие материала, хотя persistent identity сохранена | Acceptance harness сохраняет material ID из initial group identity и использует его для S04/S06. Поиск по topic оставлен только для наблюдения результата, не для отбора записи. S06 локально проверяет новые источники, group membership, версионирование и актуальную модерацию |
| Прерывание production sync может повредить отчёт run | `KeyboardInterrupt` после material checkpoint раньше приводил к `KeyError` в cancellation handler из-за отсутствующего `summary.errors` | Дефект воспроизведён тестом S12 на SQLite и исправлен: список ошибок доступен до входа в основной цикл. SQLite проверяет cancelled state, checkpoint и resume; PostgreSQL и hard process-crash поведение требуют host проверки |
| Snapshot import/export проверяется в destination schema | Повторное использование source schema могло бы скрыть merge/duplicate проблемы | S14 требует отдельную первоначально пустую `eduagent_inc_dest_*` схему; runner preflight проверяет её отдельно, сравнивает содержимое всех таблиц и повторяет import без удаления данных |
| S12 controlled interruption не эквивалентен принудительному crash процесса | Между материалами уже может существовать recovery, но процесс termination в произвольной стадии не доказан | Отчёт явно называет сценарий controlled KeyboardInterrupt/resume; forced process-crash recovery остаётся backlog и не объявляется пройденным |
| Запуск multiprocessing lock test на Windows | Worker может зависнуть или оставить session lock | Worker передаёт этап/ошибку через Pipe; независимое соединение проверяет idle state владельца lock в `pg_stat_activity`; bounded join/terminate сохранены. Повторная host-проверка ещё требуется |
| Ошибка compatibility introspection при ограниченном SELECT | Doctor может не прочитать schema version marker | Доктор сообщает unreadable/incompatible и не меняет структуру; администратор должен дать SELECT на служебные таблицы либо проверить схему вручную |
| Конфигурация/данные конкретной отборочной версии неизвестны | Система может не совпасть с сокращённым заданием/ожидаемыми атрибутами | Полная матрица модуля А задаёт цели; конфигурация и модули взаимозаменяемы; не кодировать неизвестное задание как факт |
| Ограничения компьютера отбора отличаются от домашнего | Скорость/доступная память может не совпасть с ожиданием | i7-8700/32 GB/Windows 10 считать ориентиром; sequential concurrency и заданные deadlines; измерить на целевом компьютере, не переносить домашние бенчмарки |

## Единственный открытый release gate до v0.5

- Запустить подготовленный `scripts/run_final_v04_e2e.py` в отдельной свежей DML-only схеме a06 (a05 уже содержит данные; при занятости выбрать другой новый suffix) с установленной локальной `qwen3.5:4b`, внешней сетью физически отключённой и deadline 900 секунд. Runner использует production `sync_sources`, сохраняет пофазный JSON, делает replay/edit/export и никогда не переводит `needs_review` в approved. Затем проверить смысловую корректность записей и criterion evidence по [финальному аудиту](FINAL_V04_RELEASE_AUDIT.md).
- Не начинать v0.5 до фактического Real-AI E2E и review его отчёта. PostgreSQL host acceptance повторять не нужно.

## Неблокирующий технический backlog

- При необходимости отдельно проверить полный аварийный exit процесса внутри стадии и recovery, поверх текущего controlled interruption теста.
- Миграционный план для схемы после v1; review транзакций и PostgreSQL-specific JSON/FK/unique constraints.

## Поздний технический backlog

- D18 значимость признаков, D19 граф последовательности с единственным источником направленных рёбер, D21–D23 профилирование и визуальная аналитика.
- D25 topic gaps, D26 content generation, D27 generation moderation/admission с сохранением всех отвергнутых попыток.
- D29–D30 автоматический конкурсный отчёт, затем interface/packaging.
- Scene detection, pHash, дополнительные редкие форматы, GPU и strict pre-write disk quota отложены и не блокируют v0.4.

## Export, graph and generation acceptance boundaries

- a06's original export failure was a runner path mismatch (`pipeline-results/analysis` versus configured `analysis.output_dir`). The code and immutable-fixture regression now cover the correct path and provenance chain; live export against the existing a06 database is still pending because no DSN is present in this process.
- Graph persistence updates current analytical `previous_ids`/`next_ids` after analysis. Export permits that difference only when a complete successful graph-stage record set for the current approved selection proves the exact directed projection. If the approved selection changes or graph evidence is stale/incomplete, export rejects it and the graph should be recomputed.
- Feature influence is a descriptive similarity sensitivity, not causal or supervised importance. It may be dominated by field length/tokenization and does not establish pedagogical relevance.
- Topic-gap proposals are signals from stated prerequisites and configured topic counts, not proof that a topic is absent from every source. A human must select a proposal before generation.
- The generation → analysis → moderation → storage workflow is implemented but has not used real Ollama or PostgreSQL in this cycle. Rejected candidates should remain in history; only current, active, successfully moderated approved rows are eligible for educational use.
- The new v4 annotation prompt is not verified by a new real inference. The saved a06 annotation and subject label include semantic quality limitations; code changes and tests do not retroactively alter that result.
