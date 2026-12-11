# Технические риски и backlog

## Актуальные риски

| Риск | Последствие | Меры / резервный вариант |
|---|---|---|
| Subject/topic mismatch на небольшом v0.3.3 acceptance set | Отдельные междисциплинарные материалы могут быть классифицированы неверно; строковое совпадение не измеряет полное качество | Уточнены промпты о контексте дисциплины и компактном topic; краткий offline host rerun и ручная проверка output. Нет жёстких предметных правил и облачного fallback |
| Ограниченная скорость CPU Qwen | Длинные материалы могут не уложиться в бюджет | Последовательная работа, `think=false`, лимиты chunk/output, операции кэшируются, `partial` сохраняет coverage и пропуски |
| LLM может ошибиться семантически при валидном JSON | Аналитические атрибуты могут быть неточны | Отделять structural validity от ручного semantic review; сохранять исходный контент/evidence и не заявлять validation passed для смысла |
| Chunk aggregation теряет межфрагментный контекст или упирается в контекст | Сводка неполна | Ограниченный aggregation prompt; chunks/coverage/skipped count сохраняются; partial не маскируется |
| Evidence система связывает результат с переданными блоками, а не доказывает каждую фразу | Provenance поддерживает аудит, но не гарантирует логическое следование | `evidence_reference_integrity` отдельно от `context_considered`; `field_level_support_status=not_evaluated`; ручной review отдельно; не добавлять автоматическую confidence |
| Bounded chunk selection не покрывает весь длинный материал | Текст остаётся в content, но часть не передаётся модели в данном запуске | Явные counters/indexes и `coverage_by_chunks`/`coverage_by_chars`; `partial`; сохранять полный content и выполнить host проверку представительности выборки |
| ASR/OCR могут содержать ошибки | Анализ может повторить неверный текст | Исходные ASR/OCR неизменны, происхождение сохраняется; производная формулировка не подменяет транскрипцию; качество ASR не оптимизируется на этом этапе |
| Ollama/cloud settings не доказывают полную offline-изоляцию | Системный процесс/ОС может иметь другие сетевые функции | `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`, host acceptance с отключённой сетью; local URL policy отдельно не выдаётся за air-gap proof |
| Sandbox ограничивает системные cache каталоги | uv lock-check и loopback могут не работать в Codex | Использовать `.venv` существующего проекта и host команды PowerShell; не переустанавливать зависимости без нужды |
| Домашний benchmark не переносится на i7-8700 | План времени может быть завышен | Замерить на целевом CPU; текущие host показатели лишь факт конкретного компьютера |
| Материал содержит adversarial prompt text | Модель может следовать инструкциям внутри источника | Короткий system policy, маркировка содержимого как недоверенного, нет инструментов/секретов/сетевых функций в analyzer |

## Технический backlog

- Повторить три проблемных acceptance cases и cache replay, сохранив `benchmark_host_v033_v2.json` и не перезаписывая исторический benchmark.
- Повторно зафиксировать offline host run после coverage/provenance/prompt fixes.
- Собрать ручную оценку аннотаций, lesson type, difficulty, prerequisite/outcome inference.
- Развести визуально-контекстные summary при материалах без текста в acceptance review, если текущая модель часто даёт partial/unknown.
- В последующих версиях реализовать методическую модерацию, PostgreSQL, образовательные связи, feature importance, topic-gap detection, generation, статистику/reporting и UI.
- В v0.9 измерить фактические runtime/memory и тонко настроить chunk budgets на конкурсном i7-8700.

Ранее отмеченные scene detection, pHash, дополнительные форматы, GPU acceleration и strict pre-write disk quota не входят в v0.3.3 и не блокируют этот этап.
