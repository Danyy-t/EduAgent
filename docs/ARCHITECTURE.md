# Архитектура EduAgent

AI foundation adds a typed MaterialEnvelope assembler (`materials.json` + recursive `extraction.json` + inventory manifest), provider capability contracts and operation result/cache layer. The accepted project policy is local Ollama only; cloud API configurations are rejected. Prompt templates are versioned, and structural schema validation is distinct from optional semantic quality checks. v0.3.2 adds an enrichment orchestration layer for local OCR, ASR, Vision and subtitle timelines while preserving original extraction records.

## Контракт передачи в AI Engine (техническая граница)

Передаётся JSON `LearningMaterialEnvelope`: стабильный `material_id` (SHA-256 от нормализованного ключа группировки), `source_files[]` (source_id/URI/hash), `text`, `blocks[]`, `tables[]`, `artifacts[]` (artifact_id, parent_id, root_id, type, path, sha256, size, timestamps, origin, requires_analysis, status), `processing_status`, `errors[]`, `warnings[]`. Кадры и аудиосегменты связаны с медиаисточником и корневым материалом. AI Engine получает provenance, не получает утверждение о семантическом содержимом, если оно не было распознано.

v0.2.4 добавляет `RecursiveExtractor`: обработка исходных вложений и архивных членов, root/parent/depth provenance, дедупликация по SHA-256 и пределы глубины, размера и числа объектов. Кадры и аудиосегменты являются терминальными артефактами. PPTX media members передаются существующему MediaExtractor.

Реализация v0.1 Core и её ограничения фиксируются в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md). Настоящий документ описывает целевую архитектуру, включая компоненты будущих этапов.

## v0.3.2 Multimodal enrichment

`MultimodalEnrichmentEngine` accepts MaterialEnvelope, keeps the original text and artifacts, and adds typed OCR/ASR/Vision results plus subtitle/ASR timeline. It only passes individual verified artifacts to the relevant adapter. OCR uses local Tesseract; ASR uses a local Faster Whisper directory on CPU; Vision routes to the existing loopback Ollama provider. Each operation has its own status, provenance, source/artifact ids and atomic content-addressed cache. Unavailable OCR/ASR/Vision remains explicit; no synthetic content or cloud fallback is introduced. One material's error does not cancel later materials. A shared budget limits future operations, and ASR can be terminated in an isolated worker. Actual local Tesseract, Whisper and the updated Vision request still require host verification.

## Принципы

Модульный монолит на одном компьютере; явные интерфейсы компонентов; файловая очередь/локальная работа при отсутствии сети. Рабочий AI-профиль теперь строго LOCAL FIRST / OFFLINE FIRST / ZERO PAID API: Ollama по loopback, без облачных API, ключей, fallback и автозагрузки моделей. Архитектурная абстракция остаётся расширяемой, но облачный режим конфигурацией проекта запрещён. Никакая конкретная дисциплина или схема входного датасета не является обязательной.

## Поток обработки

```mermaid
flowchart LR
 S[Папки и внешние источники] --> A[Адаптеры источников]
 A --> I[Инвентаризация и дедупликация]
 I --> E[Экстракторы текста и медиа]
 E --> N[Нормализация и аналитическая запись]
 M[Методические документы] --> R[Извлечение требований]
 N --> V[Проверка и модерация]
 R --> V
 V --> P[PostgreSQL: материалы, результаты, происхождение]
 P --> F[Профилирование и статистика атрибутов]
 P --> T[Темы и образовательные связи]
 T --> G[Поиск пробелов и генерация текста]
 G --> V
 P --> O[Отчёт HTML/Markdown/DOCX]
```

## Компоненты

- **Запускатель/конфигурация:** профиль задания задаёт включённые шаги, входы, лимиты, таймауты и режимы источников.
- **Адаптеры источников:** локальные папки как базовый источник; отдельные плагины для URL/облачных дисков/API. Повторный обход инкрементален.
- **Инвентаризация:** MIME/расширение, размер, контрольная сумма, время изменения; карантин неподдерживаемых/повреждённых объектов.
- **Экстракторы:** интерфейс `extract(file)->структурированный результат`; отдельные обработчики PDF, DOCX, XLSX, PPTX, HTML, текстов, изображений, аудио и видео; рекурсивное извлечение и content-addressed cache. Внешний мультимодальный API не используется; локальные OCR/ASR — отдельные будущие этапы.
- **Сборщик материалов:** каноническая запись, аннотация и ссылки на фрагменты/вложения; сохраняет происхождение и уверенность извлечения.
- **Local AI Engine:** Pydantic MaterialEnvelope и AI result contracts; Ollama adapter на loopback с version/tags/show/chat, JSON Schema, text и image payload; capability validation, digest-aware atomic AI cache, semantic quality hook, provenance, wall/model/cache timing, `force` и строгое отсутствие cloud fallback. Реальная интеграция была подтверждена пользователем на предыдущем коде; обновлённый v2 prompt/cache acceptance ожидает повторного host benchmark.
- **Методические требования и модерация:** требования представляются версионируемыми пунктами; на планируемом этапе локальная модель выдаёт проверяемый ответ с доказательствами и неопределённостью.
- **Аналитика:** профилирование каждого атрибута, важность/сходство с объяснением, тематические связи и ориентированный граф «предшествует»; порядок не выводится кластеризацией.
- **Генерация:** предложение пробелов → выбор темы человеком → генерация текста → повторная модерация → запись с меткой synthetic и происхождением.
- **Хранилище:** PostgreSQL, предоставленная серверная БД; миграции только согласованной прикладной схемы. Не клонировать и не бэкапить серверную БД. Локальный файловый кэш — только извлечённые артефакты/статус, с очисткой по конфигурации.
- **Интерфейс и отчёт:** русскоязычный лёгкий UI для запуска/просмотра статусов и подтверждения генерации; отчёт формируется автономно, даже если UI недоступен.

## Дедупликация и данные

Разделить `source_asset`, `material`, `extraction_run`, `criterion_result`, `learning_edge`, `generated_material`. Идентичность исходника: нормализованный URI/путь плюс хеш содержимого; для семантически повторного материала — предупреждение по сходству, без автоматического слияния. Уникальные ограничения и upsert делают повторный запуск идемпотентным. Версионировать экстракторы, правила и промпты, хранить время/источник результата.

## Границы и режим отказа

Ollama недоступна: extraction и подготовка локальных данных продолжаются, AI operation получает явный статус ошибки/недоступности и может быть возобновлена; внешнего fallback нет. Для неподдержанного экстрактора сохраняется причина, сбой одного файла не останавливает пакет. Сокращение до 120 минут поддерживается ограничением контекста/генерации, последовательностью, кэшем, сохранением промежуточного состояния и предварительной подготовкой модели. Производительность должна быть измерена на целевом компьютере; домашние показатели не переносятся автоматически.
