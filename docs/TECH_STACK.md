# Технологический стек

Рабочая платформа — Windows, Python 3.12, CPU-first и локальные технологии. Главная политика: **LOCAL FIRST — OFFLINE FIRST — ZERO PAID API**. В production-конфигурации используются только Ollama на loopback и ранее загруженные локальные модели; облачный fallback и автоматический pull запрещены.

| Область | Технология | Текущее состояние |
|---|---|---|
| Конфигурация/контракты | Python 3.12, YAML, Pydantic v2, `.venv`, `uv.lock` | Strict typed config и валидация |
| Извлечение | Существующие extractors, PyMuPDF, python-docx, python-pptx, openpyxl, Pillow, FFmpeg | v0.2.7 принят; повторно используется без переписывания |
| Локальная LLM | Ollama HTTP API, Qwen3.5:4b | Локальная интеграция v0.3.1 принята; проектная политика запрещает обязательные облачные API/fallback |
| Structured output/cache | Ollama JSON Schema, Pydantic, atomic SHA-256 caches | Реализованы отдельные AI operation, policy и moderation caches; unit tests проходят |
| OCR/ASR/Vision | Tesseract 5.4.0, Faster Whisper 1.2.1 CPU INT8, Ollama Vision | Пользователь подтвердил v0.3.2 host pipeline; локальные артефакты повторно используются модератором |
| Material Analysis | MaterialAnalysisAgent + AnalyticalRecord | Пользователь принял v0.3.3 benchmark v2 (3 materials; subject 3/3, topic 2/3 буквальных checks). См. development status и лимиты метрик |
| Methodological Moderation | Pydantic policy/evaluations, existing extractors, Ollama | v0.3.4 принят пользователем как рабочая основа с ограничениями; D10 partial. Исторический v3 offline benchmark оценил 6/6, совпадение decisions было 1/6 |
| Хранение результатов | Atomic JSON/JSONL/CSV и файловые cache | Checkpoints, resume/force, отдельные подробные moderation records |
| Database | PostgreSQL, SQLAlchemy 2.0, psycopg 3 | v0.4: repository, schema v1, identities, version history, moderation details and incremental `sync` implemented; real PostgreSQL host acceptance required |
| Графы/UI/отчётность | NetworkX-аналог, Streamlit | Будущие этапы |

## PostgreSQL v0.4

PostgreSQL подключается через отдельный optional extra `postgres`; DSN берётся только из переменной окружения, секрет не встраивается в YAML или журналы. SQLite используется в тестах для проверки моделей/транзакций с включёнными foreign keys, но не как рабочая замена PostgreSQL. У модели данных отдельная версия schema v1; автоматических миграций старых production schemas пока нет.

Единственная аналитическая таблица зеркалирует текущую `AnalyticalRecord` (16 атрибутов). Источники и псевдонимы, версии контента, стадии, provenance/coverage, результаты модерации по критериям и история запусков вынесены в technical tables. Изменение хэша обновляет content version при сохранении logical material ID, если идентичность установлена правилами exact source/group membership. Неоднозначные совпадения содержимого не объединяются.

## Конфигурация модерации

`configs/local.yaml` содержит strict `moderation` блок: enabled, optional requirements path (по умолчанию отсутствует), отдельные output/cache каталоги, model, budgets, max chunks, chunk size, context reserve, policy chunk cap, cache toggle, scoring strategy и handling неизвестных критериев. Retry/timeouts и генерационные параметры переиспользуются из общего `ai` config. Путь к реальной конкурсной методичке указывается при запуске и не закреплён в production YAML.

## Обоснование решений

В v0.3.4 используются готовые document extractors и существующие Ollama Structured JSON/Pydantic/cache контракты. Числовые word/character bounds детерминированы; условие и mandatory независимы; evidence хранится раздельно для поддержки, применимости и нарушения. Schema различает явно `unknown` и отсутствие поля; unconditional всегда applicable, conditional N/A требует полной проверки и основания, отрицательные cited statements не являются подтверждением выполнения. Рабочая базовая реализация принята пользователем с ограничениями; D10 остаётся partial. Исторический host v3 benchmark подтвердил реальные offline calls, но решения совпали с ожиданиями только 1/6, поэтому это не доказательство достаточной точности или конкурсной готовности. Ошибки/неполное покрытие не превращаются в approve. Дополнительные модели и системные зависимости не устанавливались.

Result-cache replay сбрасывает текущие calls/tokens в ноль и переносит исторические usage в отдельные поля. На host v3 operation cache повторно использовал 24/24 moderation operations без вызова модели; result cache не имел hits, поскольку outcomes были partial. v3 end-to-end был 399.62 с (25 вызовов/16,598 токенов); synthetic set имел противоречивые expected labels и не является baseline прогнозом времени на целевом CPU.

## Офлайн развёртывание

Перед отключением сети на машине заранее установить Python/пакеты, Ollama и необходимую модель; сверить `ollama list`. На Windows задать `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`, запустить `eduagent ai doctor`, физически отключить внешний интернет и провести приёмочные прогоны. Локальный URL и эти переменные сами по себе не доказывают air-gap. Модель не скачивается EduAgent. Portable комплект остаётся задачей v1.0.

## Education and generation additions

The initial Education Engine uses standard Python collections and token normalization; NetworkX is not required for the current prerequisite graph. SQLAlchemy persists graph stage evidence and materializes `previous_ids`/`next_ids` transactionally. Generation reuses the configured local Ollama provider, Pydantic response validation, prompt files, analysis and moderation agents, and the existing PostgreSQL schema. No new dependency or remote API is required. Real-model generation and PostgreSQL host persistence remain unverified.
