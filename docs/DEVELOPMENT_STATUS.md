# EduAgent — состояние разработки

Обновлено: 2026-12-11.

## Актуальный статус

**v0.3.4 Methodological Moderation Agent реализован в коде и проходит локальные модульные проверки. Реальная приёмка с Ollama и отключённой сетью в этой среде не выполнялась; этап ожидает host-приёмки пользователя. PostgreSQL/v0.4 не начат.**

Основные компоненты:

- Типизированные `ModerationPolicy`, `PolicyCriterion`, `CriterionEvaluation`, `ScoreSummary`, `ManualReview` и `ModerationResult` в `src/eduagent/moderation.py`.
- Извлечение TXT/Markdown/DOCX/PDF через существующий `ExtractorRegistry`; PDF OCR может переиспользовать текущий Tesseract адаптер. Методический источник сохраняет исходный SHA-256, извлечённый текст и provenance. Настроенный файл исключается из обычного inventory/extract/group.
- Локальная Ollama использует существующие Structured JSON/Pydantic и AI operation cache. Нет облачного fallback, скачивания модели или вымышленных результатов.
- Раздельные policy/result caches; policy учитывает исходный digest, модель/digest, prompt/schema версии и параметры; модерация учитывает analytical/policy digests и настройки. Результаты записываются атомарно. Неуспешная операция не кэшируется как решение.
- Проверка цитат выполняется по исходным span-ам. `approved/rejected/needs_review` вычисляет детерминированный код. Условные `not_applicable` не блокируют решение. Score использует заданные веса только когда они явно присутствуют у всех проверенных критериев, иначе равные веса по проверенным критериям; при нуле проверенных критериев или технической неудаче score равен `null`.
- CLI: `eduagent moderation policy` и `eduagent moderate`; JSON, JSONL, per-material outputs и updated JSON/JSONL/CSV export.
- Синтетические fixtures генерируются `scripts/generate_moderation_fixtures.py`. `scripts/benchmark_moderation.py` предназначен для реального локального прогона и cached replay; он не создаёт фиктивные ответы.

### Текущие локальные проверки

- `tests/test_moderation.py`: **18 passed** (fake provider только для модульных тестов; 2 Typer/Click deprecation warnings).
- Полный suite: **118 passed, 4 skipped, 0 failed, 7 warnings** за 16.41 с (122 collected).
- Пропуски: 3 media integration checks и 1 embedded PPTX-video check — sandbox не обнаружила FFmpeg/FFprobe. Это не относится к модератору.
- Warnings: Typer/Click и SWIG/PyMuPDF deprecations. После pytest summary Python дополнительно напечатал SWIG `swigvarlink` deprecation.
- CLI config validation и help проходят. `ai doctor --test-request` проверен, но loopback `127.0.0.1:11434` заблокирован sandbox (WinError 10013). Реальные Ollama inference, offline moderation benchmark и производительность не проверялись в sandbox. Исторический v0.3.3 benchmark описан ниже; benchmark v0.3.4 ещё не сохранён.
- Поиск сохранённого host pytest log текущей проверки: в tracked project files log не найден.

## Контракт и осторожность решений

- Переход `AnalyticalRecord.moderation_status` совместим и аддитивен: разрешён `needs_review` наряду с прежними `pending/approved/rejected`; старые записи продолжают читаться.
- Основная analytical запись меняет только moderation status/score; подробный результат хранится отдельно. Семантические значения анализа и исходный content не переписываются.
- Неизвестная обязательность, неоднозначность, неполное policy extraction, неполное покрытие или недостаточное evidence исключают approve. Отсутствие evidence не трактуется как нарушение.
- `rejected` при достоверном нарушении — успешная техническая операция; failed/partial status операции не подменяется педагогическим решением.
- Policy и учебные материалы считаются недоверенными данными. Извлечение явно отделяет требования от инструкций управлять агентом.

## Состояние v0.3.3 и пользовательская host-приёмка

Пользователь подтвердил offline benchmark на Qwen3.5:4b. Файлы `benchmark_host_v033.json`, `benchmark_host_v033_v2.json` и их run artifacts сохранены без изменений.

Последний benchmark v2: 3 материала/3 records; success 2, partial 1, failed 0; 316.3910363 с; 8 вызовов модели; 12,206 текущих токенов; 0 hits/8 misses; структурная валидность 3/3; ссылочная целостность 3/3; subject 3/3; topic 2/3. Cached replay: 0.7222695 с, 8 hits, 0 вызовов, 0 текущих токенов, 12,206 исторических токенов.

Экология: 31,869 символов; 12 chunks, 6 обработано/6 пропущено; chunk coverage 0.5, character coverage 0.46029056; 6 вызовов; 227.1215 с; partial; детерминированное partial merge после пропуска LLM aggregation из-за бюджета контекста. Линейная регрессия: предмет/тема прошли строковую проверку. Материал `38528353d0564e68e493`: subject прошёл, topic mismatch. Field-level semantic support остаётся `not_evaluated`; ручная экспертная проверка не заявляется.

## Host acceptance v0.3.4

Требуется запустить PowerShell-команды из README/TEST_PLAN при `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1` и физически отключённом интернете. Они должны сохранить фактические ответы/метрики под `docs/demo_moderation/`, проверить policy extraction, несколько материалов, decisions, citations, score, force/cache replay и тесты. Полученные факты следует добавить в этот раздел, не перезаписывая исторические v0.3.3 artifacts.

## История

- v0.3.3 Material Analysis принят пользователем; benchmark v2 выше. Coverage/provenance ограничения и несовпадение topic зафиксированы.
- v0.3.2 Multimedia Understanding: пользователь подтвердил OCR/ASR/Vision, реальную транскрипцию и кэширование.
- v0.3.1 Local AI Foundation: Ollama/Qwen3.5:4b, локальный Structured JSON и запрет платных API.
- v0.2.7 Extraction Stabilization: принят; рекурсивный cache и inventory/grouping сценарии проверены.
- v0.1.1 Core Validation: принят.
