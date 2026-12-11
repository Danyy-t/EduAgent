# Технологический стек

Рабочая платформа — Windows, Python 3.12, CPU-first и локальные технологии. Главная политика: **LOCAL FIRST — OFFLINE FIRST — ZERO PAID API**. В production-конфигурации используются только Ollama на loopback и ранее загруженные локальные модели; облачный fallback и автоматический pull запрещены.

| Область | Технология | Текущее состояние |
|---|---|---|
| Конфигурация/контракты | Python 3.12, YAML, Pydantic v2, `.venv`, `uv.lock` | Strict typed config и валидация |
| Извлечение | Существующие extractors, PyMuPDF, python-docx, python-pptx, openpyxl, Pillow, FFmpeg | v0.2.7 принят; повторно используется без переписывания |
| Локальная LLM | Ollama HTTP API, Qwen3.5:4b | Пользователь подтвердил offline inference v0.3.3; v0.3.4 host run ожидается |
| Structured output/cache | Ollama JSON Schema, Pydantic, atomic SHA-256 caches | Реализованы отдельные AI operation, policy и moderation caches; unit tests проходят |
| OCR/ASR/Vision | Tesseract 5.4.0, Faster Whisper 1.2.1 CPU INT8, Ollama Vision | Пользователь подтвердил v0.3.2 host pipeline; локальные артефакты повторно используются модератором |
| Material Analysis | MaterialAnalysisAgent + AnalyticalRecord | Пользователь принял v0.3.3 benchmark v2 (3 materials; subject 3/3, topic 2/3 буквальных checks). См. development status и лимиты метрик |
| Methodological Moderation | Pydantic policy/evaluations, existing extractors, Ollama | Код v0.3.4 и unit tests готовы; реальная host moderation не подтверждена |
| Хранение результатов | Atomic JSON/JSONL/CSV и файловые cache | Checkpoints, resume/force, отдельные подробные moderation records |
| Database | PostgreSQL, SQLAlchemy, psycopg | v0.4, не начат |
| Графы/UI/отчётность | NetworkX-аналог, Streamlit | Будущие этапы |

## Конфигурация модерации

`configs/local.yaml` содержит strict `moderation` блок: enabled, optional requirements path (по умолчанию отсутствует), отдельные output/cache каталоги, model, budgets, max chunks, chunk size, context reserve, policy chunk cap, cache toggle, scoring strategy и handling неизвестных критериев. Retry/timeouts и генерационные параметры переиспользуются из общего `ai` config. Путь к реальной конкурсной методичке указывается при запуске и не закреплён в production YAML.

## Обоснование решений

В v0.3.4 используются готовые document extractors и существующие Ollama Structured JSON/Pydantic/cache контракты. Для измеримых требований применяется код, смысловые критерии группируются в минимальное число локальных LLM запросов с прозрачным chunk coverage. Ошибки, неполное покрытие и недоступность модели не превращаются в успешные оценки. Дополнительные модели и системные зависимости не устанавливаются.

## Офлайн развёртывание

Перед отключением сети на машине заранее установить Python/пакеты, Ollama и необходимую модель; сверить `ollama list`. На Windows задать `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1`, запустить `eduagent ai doctor`, физически отключить внешний интернет и провести приёмочные прогоны. Локальный URL и эти переменные сами по себе не доказывают air-gap. Модель не скачивается EduAgent. Portable комплект остаётся задачей v1.0.
