# EduAgent

> **Состояние на 2026-12-12:** актуальный sandbox acceptance: pytest **221 passed, 7 skipped, 0 failed, 7 warnings**; FFmpeg/FFprobe tests прошли, а PostgreSQL/Ollama host-приёмка остаётся открытой. Это не конкурсный балл; см. [актуальный статус](docs/DEVELOPMENT_STATUS.md) и [матрицу критериев](docs/SCORING_MATRIX.md).

## Review package

Предыдущий source-review архив (не пересобран после текущего acceptance run): [EduAgent_Review_20261212.zip](EduAgent_Review_20261212.zip); SHA-256: [checksum](EduAgent_Review_20261212.zip.sha256). Архив проверен на CRC и безопасные относительные пути. Он содержит исходный код, документацию, конфигурации, синтетические материалы и сводку pytest на дату сборки архива; из него исключены `.venv`, модели, `.env`, host PostgreSQL snapshot и host-derived мультимедийные результаты. Это пакет для ревью исходников, не автономный EXE или готовый офлайн runtime.

## 6.1 Назначение проекта

EduAgent — исследовательский прототип для компетенции «Машинное обучение и большие данные» регионального чемпионата «Московские профессионалы 2027». В этой версии проверяется только **модуль А: сбор и предварительная обработка учебных материалов**.

Задача модуля — извлечь содержимое учебных файлов, сформировать аналитические записи, описать мультимедийные материалы, проверить их по заданной методике и сохранить результаты с происхождением данных и решениями модерации.

**Состояние кода:** стабилизация Module A продолжается. Последний локальный полный suite и границы текущей проверки указаны в актуальном блоке выше и `docs/DEVELOPMENT_STATUS.md`. **Статус:** исследовательский прототип, не конкурсная поставка. Основные этапы Module A и ограниченные результаты реального запуска имеются. Полный автономный комплект и запуск на чистом Windows-компьютере пока не подтверждены. Модули Б–Д в проект не входят. Официальные требования и веса критериев приведены в [матрице соответствия](docs/SCORING_MATRIX.md); наличие кода не гарантирует конкурсных баллов.

## 6.2 Что уже реализовано

Каждый пункт ниже описывает существующий этап. Команды для исходников приведены в разделе 6.10.

| Этап | Вход | Что выполняет | Результат |
|---|---|---|---|
| Инвентаризация | Локальные каталоги и файлы из YAML | Рекурсивно собирает идентификаторы, хеши, размеры и сведения об источниках | JSON-манифест файлов |
| Извлечение | Файлы поддерживаемых форматов | Извлекает текст, таблицы и вложенные медиа; ZIP обрабатывается с ограничениями глубины и размера | JSON результата извлечения и артефакты |
| Группировка | Инвентарь файлов | Объединяет файлы по отдельному файлу, каталогу, имени, автоматическому правилу или манифесту | `LearningMaterial` JSON |
| Подготовка | Манифест, материалы и результаты извлечения | Собирает provenance и входные данные в конверт одного материала | `MaterialEnvelope` JSON на материал |
| Мультимодальное обогащение | `MaterialEnvelope` и доступные локальные инструменты | OCR изображений, ASR аудио, Vision-описания и сведения о результатах/ошибках | `EnrichedMaterial` JSON с provenance |
| Анализ материала | Текст и сохранённые описания медиа | Локальная LLM предлагает дисциплину, тему, аннотацию, понятия, результаты обучения и сложность | Аналитические JSON, JSONL и CSV; статус, полнота, предупреждения и ссылки на исходный контекст |
| Методическая модерация | Аналитическая запись и извлечённая политика из файла методики | Проверяет применимость и критерии; хранит технический статус отдельно от решения и полноты проверки | Политика, результат модерации и обновлённые записи |
| PostgreSQL sync | Настроенные источники, методика, локальная модель и PostgreSQL | Повторно сканирует источники, запускает этапы и сохраняет версии/связи идемпотентно | Полный снимок хранилища и отдельная выборка одобренных материалов |
| Анализ образовательных данных | Текущие одобренные записи в БД | Считает описательную абляцию признаков, направленные концептуальные зависимости и гипотезы пробелов | JSON-результаты; доказательность D18/D19/D25 ограничена, см. раздел 6.13 |
| Генерация по выбору пользователя | Явно выбранная тема или ID выбранного предложения | Создаёт учебный текст, анализирует и модерирует его, сохраняет результат и решение | Запись и результаты workflow; в демонстрации a06 сгенерированных материалов нет |

`START_HERE.html` открывает сохранённые результаты в обычном браузере. Это статический просмотр примеров, а не новый конкурсный dashboard.

## 6.3 Соответствие конкурсному заданию

Краткий статус по ключевым критериям приведён ниже. Полная таблица с формулировками, официальными баллами, доказательствами и оговорками — в [SCORING_MATRIX.md](docs/SCORING_MATRIX.md).

| Критерий | Требование | Реализация | Статус | Как проверить |
|---|---|---|---|---|
| D8–D9 | Загрузка и аналитическая запись | Инвентарь, extractors, LLM-анализ; обнаружено некорректное описание процесса в аннотации, добавлены fallback и флаг проверки | Частично реализовано | `demo/results/research_dataset.json`; targeted tests из `tests/test_material_analysis.py` |
| D10–D12 | Допустимость, хранение и повторная обработка | Fail-closed модерация, PostgreSQL, повторный sync | Хранение/повтор подтверждены ограниченными acceptance; качество модерации ограничено | `demo/results/verification_summary.json`, `docs/POSTGRES_HOST_ACCEPTANCE.md` |
| D14–D16 | Разноформатное и мультимодальное наполнение датасета | Существующие extractors, OCR/ASR/Vision, полный snapshot отдельно от approved export | Частично реализовано | `demo/results/multimodal_a06.json`, `demo/results/research_dataset.json` |
| D18–D19 | Значимость признаков и предыдущие/последующие материалы | Равновесная leave-one-feature-out абляция и концептуальные prerequisite-ребра | Частично реализовано; методологическая достаточность не подтверждена | Исходники `src/eduagent/education.py`; актуальный реальный граф в demo не сохранён |
| D21–D23 | Структура, частоты и характеристики текстов | Схема БД документирована; полный профиль частот/длин и визуализации отсутствуют | Частично / не реализовано | [POSTGRES_SCHEMA.md](docs/POSTGRES_SCHEMA.md), [SCORING_MATRIX.md](docs/SCORING_MATRIX.md) |
| D25–D27 | Пробелы, выбранная тема и сохранение генерации | Гипотезы coverage, пользовательский выбор темы, workflow модерации/сохранения | Частично; генерация в a06 не демонстрировалась | `src/eduagent/gap_analysis.py`, `src/eduagent/generation/workflow.py` |
| D29–D30 | Отчёт Module A | README, архитектура, аудит, схема, матрица и реальные примеры | Документы подготовлены, судейская оценка не проводилась | `README.md`, `docs/`, `demo/` |
| D31–D34 | Судейская шкала D30 | Это варианты уровней оценки D30 | Не отдельные критерии | [SCORING_MATRIX.md](docs/SCORING_MATRIX.md) |
| Модули Б–Д | Дашборд, модели прогнозирования, API, приложение, сопровождение | В этой ревизии не реализуются | Не реализовано | Полная матрица |
| D108–D123 | Инструкции, поставка и запуск | Source entry points, Windows-команды и сценарии сборки подготовлены; автономная поставка не собрана | Проверка ограничена / частично реализовано | `Check_Environment.cmd`; разделы 6.7 и 6.10 |

Полный исследовательский набор включает записи со статусами одобрения и отклонения. `approved_export` — отдельная выборка только для допустимого применения; она не заменяет полный набор и не должна использоваться как единственный результат исследования.

## 6.4 Архитектура

```mermaid
flowchart LR
  S[Каталоги / URL / ZIP] --> I[Инвентарь]
  I --> E[Извлечение текста, таблиц и медиа]
  E --> G[Группировка]
  G --> P[Подготовка MaterialEnvelope]
  P --> M[OCR / ASR / Vision]
  M --> A[Аналитическая запись]
  A --> R[Методическая модерация]
  R --> DB[(PostgreSQL: версии, результаты, provenance)]
  DB --> F[Полный снимок / approved export]
  DB --> EDU[Features / Education Graph / Gap Analysis]
  U[Явный выбор темы пользователем] --> GEN[Generation workflow]
  GEN --> A
```

Проект использует Python для существующих extractors и агентов, Pydantic для строгих записей, YAML для локальной конфигурации и PostgreSQL для версий, происхождения, модерации и синхронизации. Локальная LLM вызывается через Ollama на loopback-адресе; конфигурация проекта отключает cloud/fallback. OCR выполняется через Tesseract, ASR — через faster-whisper, обработка видео и аудио — через FFmpeg/FFprobe. PDF, Office-файлы, изображения и мультимедиа обрабатываются библиотеками из Python extras. Runtime не должен запускать `ollama pull`, устанавливать пакеты или обновлять программы.

Архитектурные решения подробно описаны в [ARCHITECTURE.md](docs/ARCHITECTURE.md) и [TECH_STACK.md](docs/TECH_STACK.md).

## 6.5 Системные требования

**Подтверждённое окружение разработки:** Python 3.12.10 x64 и uv 0.11.12; версия Python и зависимости есть в `.venv`, lock-файл прошёл `uv lock --check --offline`. Это не проверка на чистом Windows-компьютере.

**Инфраструктура из конкурсного листа:** Windows 10, Intel Core i7-8700, 32 ГБ ОЗУ, SSD 240 ГБ и HDD 1 ТБ. Это характеристики оборудования, указанного организаторами, а не измерения домашнего компьютера. Характеристики домашнего компьютера в доступной среде достоверно не прочитаны.

Рабочий набор без локальной LLM включает несколько сотен мегабайт Python-пакетов и около 0,14 ГБ сохранённой модели ASR; к этому добавляются кэш, результаты и пользовательские данные. LLM Qwen 3.5 4B требует несколько гигабайт хранилища; официальный каталог указывает примерно 3,3–4,0 ГБ для тега. Поэтому точный объём автономного комплекта зависит от версии Ollama, сборки FFmpeg, бинарного пакета Tesseract и модели. Минимальный размер диска и минимальный объём ОЗУ проекта не заявлены.

Актуальные версии и хеши файлов, которые доступны сейчас, приведены в [инвентаре компонентов](docs/COMPONENT_INVENTORY.md) и [native manifest](docs/NATIVE_RUNTIME_MANIFEST.md). Лицензионное состояние для поставки приведено в [THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md). В сохранённом a06 run указаны Ollama 0.40.21 и `qwen3.5:4b` с digest `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`; это версия исторического запуска, а не гарантия наличия такой же модели на новом ПК.

## 6.6 Быстрый старт

### Просмотр сохранённых результатов

Откройте `START_HERE.html` двойным щелчком или запустите `Start_Demo.cmd`. Для чтения JSON/CSV из каталога `demo/` не нужны Python, PostgreSQL, Ollama, интернет или Docker.

### Проверка окружения

Запустите `Check_Environment.cmd`. Скрипт проверяет архитектуру, Python/uv, конфигурацию, локальную модель, FFmpeg/FFprobe, Tesseract и языковые данные, Faster Whisper и наличие `EDUAGENT_STORAGE_DSN`; секрет не выводится. Код 0 означает, что перечисленные компоненты найдены; 1 — отсутствует сервис, модель, языковые данные, мультимодальный инструмент или DSN; 2 — нет совместимого runtime или базовой конфигурации. Скрипт read-only и не подключается к PostgreSQL. Это локальная диагностика, не тест на другом компьютере.

### Подготовка окружения разработчика

Потребуются заранее установленные CPython 3.12.10 x64 и uv. Setup не загружает Python/uv, устанавливает зависимости согласно `uv.lock`, проверяет импорты и согласованность. Тестовые зависимости добавляются только с `-WithTests`:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -WithTests
$env:PYTHONPATH = 'src'
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -m eduagent.entrypoints sync --help
.\.venv\Scripts\python.exe -m eduagent.entrypoints config_validate --config configs\teacher_demo.yaml
```

Эта команда проверяет только схему YAML, а не наличие внешних компонентов и подключение к PostgreSQL. В доступной среде полностью пройти setup-check не удалось: Windows sandbox вернул недоступный для проверки глобальный free-space, а `uv pip check` первоначально обратился к запрещённому глобальному кэшу. В скрипт добавлен проектный cache path; повторное подтверждение на обычном Windows-хосте требуется.

### Первый настоящий запуск и повторная обработка

Нужны совместимая схема PostgreSQL, локальный Ollama с уже установленной моделью, настроенные пути к инструментам и настоящий DSN только в переменной среды. Используйте [configs/teacher_demo.yaml](configs/teacher_demo.yaml) для автономного комплекта или свою копию YAML для developer installation. После подготовки окружения запуск синхронизации выглядит так:

```powershell
$env:PYTHONPATH = 'src'
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -m eduagent.entrypoints sync --config configs\example.yaml --budget-seconds 300
```

Команда перечитывает текущие источники; `--force` просит повторно выполнить доступные этапы без использования предыдущих результатов. Она изменяет подключённую БД и каталоги результатов. Не используйте её с чужой или неизвестной схемой. Настоящий sync этой ревизии не запускался: в доступной среде не обнаружены работающий Ollama/модель и FFmpeg/FFprobe/Tesseract, а DSN не предоставлен.

`Start_EduAgent.cmd` — runtime launcher, он ничего не устанавливает и не скачивает. Для настоящего запуска нужны настроенный DSN и собранный `offline_payload`. Launcher использует только loopback и включённый в комплект Ollama, запускает его с `OLLAMA_NO_CLOUD=1` и проверяет manifest/blobs модели; чужой Ollama-процесс на loopback оставляет нетронутым и не использует.

## 6.7 Установка и развёртывание без Docker

Три режима установки разделены по назначению. `Setup_Offline.cmd` устанавливает только из локального `offline_payload` и завершается ошибкой, если комплект неполон.

### A. Установка разработчика

Установите Python 3.12.10 x64 и uv совместимым с вашей организацией способом. Из корня проекта выполните:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

Добавьте тесты командой `scripts\setup.ps1 -WithTests`. Скрипт проверяет версию/разрядность интерпретатора, доступное место, блокирует изменения lock-файла и не устанавливает сам проект в editable-режиме: для запуска исходников задавайте `PYTHONPATH=src`. Build dependencies `hatchling==1.27.0` и PyInstaller не входят в runtime extras.

### B. Автономное развёртывание из локальных компонентов

Подготовитель `scripts/build_offline_payload.ps1` принимает portable CPython 3.12.10 x64, локальный `uv.exe`, готовые standalone агенты и каталог проверенных компонентов с лицензиями. Он экспортирует runtime requirements из lock, собирает wheelhouse, wheel EduAgent, переносит модель, внешние программы и хеши. Runtime installer использует `--offline`, `--no-index`, локальный `--find-links` и `--require-hashes`; он не скачивает пакеты.

Файл `offline_payload` сейчас отсутствует; переносимый Python, uv, wheelhouse, лицензии и весь набор внешних бинарников не собраны. Поэтому `Setup_Offline.cmd` пока не может завершиться успешно и не является готовой автономной поставкой. Сборка также заблокирована до фиксации решения по лицензии PyMuPDF и точной native closure PyAV/FFmpeg; сценарий не принимает непустую папку лицензий за доказательство разрешённого распространения.

### C. Standalone executables

Скрипт `scripts/build_standalone.ps1` подготавливает отдельные onedir-папки для существующих команд PyInstaller, копирует package metadata и учитывает внешние DLL-папки PyAV, NumPy и Psycopg. Он заблокирован до документированного решения о лицензиях; затем всё равно требует полноценной проверки hidden imports, DLL, метаданных, шаблонов и запуска на чистом ПК. PyInstaller нужен только на этапе сборки. В текущем окружении PyInstaller и Hatchling не установлены, сборка не запускалась и готовые EXE не созданы.

## 6.8 Подключение PostgreSQL

PostgreSQL Server на компьютере преподавателя устанавливать не нужно, если организаторы выдали сервер/схему. В проекте по умолчанию задано имя схемы `eduagent`, а создание схемы выключено (`allow_schema_create: false`). Секреты не помещайте в YAML, README, архив, аргументы команды, историю PowerShell или отчёт.

Для разового запуска безопасно запросить DSN скрытым вводом и передать его только дочернему процессу:

```powershell
$secureDsn = Read-Host 'Введите DSN для выданной организаторами схемы' -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureDsn)
try {
  $env:EDUAGENT_STORAGE_DSN = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
  $env:PYTHONPATH = 'src'
  $env:PYTHONUTF8 = '1'
  .\.venv\Scripts\python.exe -m eduagent.entrypoints db_doctor --config configs\example.yaml
  if ($LASTEXITCODE -ne 0) { throw "PostgreSQL doctor завершился с кодом $LASTEXITCODE" }
} finally {
  Remove-Item Env:\EDUAGENT_STORAGE_DSN -ErrorAction SilentlyContinue
  [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
}
```

В Developer installation read-only проверка подключения выглядит так:

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -m eduagent.entrypoints db_doctor --config configs\example.yaml
```

В установленном wheel используйте `eduagent db doctor --config configs\example.yaml`; standalone-комплект имеет `offline_payload\app\agents\eduagent-db-doctor\eduagent-db-doctor.exe --config configs\teacher_demo.yaml`. Роли нужны `CONNECT` к целевой базе и права на чтение/вставку/обновление/удаление проектных таблиц и последовательностей в предоставленной схеме; требования к конкретным объектам описаны в [POSTGRES_SCHEMA.md](docs/POSTGRES_SCHEMA.md) и [POSTGRES_HOST_ACCEPTANCE.md](docs/POSTGRES_HOST_ACCEPTANCE.md). Если `doctor` сообщает несовместимую схему или недостаток прав — остановитесь и передайте отчёт администратору/организатору. Не включайте создание схемы и не выполняйте import в конкурсную БД без отдельной инструкции.

## 6.9 Настройка входных данных

Скопируйте пример и укажите ваши каталоги и файлы:

```yaml
source:
  kind: local
  locations:
    - ../demo/input
  grouping_mode: folder
  grouping_manifest_path: null
```

`locations` задаются относительно YAML-файла. Группировка поддерживает `file`, `folder`, `manifest`, `filename`, `auto`; CSV/JSON manifest связывает файлы с логическими материалами. Ограничения глубины, размера вложений, PDF-страниц и видео-кадров задаются в `extraction`.

Методические рекомендации указываются в `moderation.requirements_path` или совместимом `methodology_path`. Файлы методики поддерживаются в форматах TXT, Markdown, DOCX и PDF. Существующие extractors материалов поддерживают TXT/Markdown/HTML/CSV/JSON, PDF, DOCX/PPTX/XLSX, ZIP, изображения PNG/JPEG/WebP/BMP/TIFF/GIF, аудио MP3/WAV/OGG/M4A/FLAC/AAC, видео MP4/AVI/MKV/MOV/WebM/MPEG/MPG/M4V. Часть мультимодальных и вложенных форматов требует внешние программы; поддержка одного расширения не обещает полноту каждого документа.

## 6.10 Запуск существующих агентов

Ниже — команды исходной версии. После setup назначьте `PYTHONPATH=src` и `PYTHONUTF8=1`; каждый вызов использует локальный Python окружения. `--help` показывает полный набор параметров. В установленном пакете отдельные wrappers названы `eduagent-inventory`, `eduagent-extract` и т. п.; готовых `.exe` пока нет.

| Агент / команда | Назначение, вход и параметры | Выход |
|---|---|---|
| `inventory` | `... inventory --config configs\example.yaml [--output path]`; перечисляет источники | `eduagent-manifest.json` |
| `doctor` | `... doctor [--config configs\example.yaml]`; проверяет доступность Python-зависимостей и настроенных средств | Диагностика в консоли |
| `extract` | `... extract --config configs\example.yaml [--force]`; извлекает найденные документы | `results/extraction.json`, извлечённые артефакты и кэш |
| `group` | `... group --config configs\example.yaml [--mode file\|folder\|manifest\|filename\|auto]` | `results/materials.json` |
| `prepare` | `... prepare --config configs\example.yaml`; читает манифест, материалы и extraction JSON | `results/material_envelopes/*.json` |
| `enrich` | `... enrich --config configs\example.yaml [--material-id ID] [--envelopes-dir DIR] [--output DIR] [--force] [--budget-seconds N]` | `EnrichedMaterial` JSON по материалу |
| `analyze` | `... analyze --config configs\example.yaml [--material-id ID] [--limit N] [--force] [--no-resume] [--output DIR]` | аналитические JSON, JSONL и CSV |
| `policy` | `... policy --config configs\example.yaml [--requirements-path FILE] [--force]`; подкоманда `moderation policy` | `policy.json` и её статус |
| `moderate` | `... moderate --config configs\example.yaml [--analysis-dir DIR] [--enriched-dir DIR] [--requirements-path FILE] [--material-id ID] [--limit N] [--force]` | JSON/JSONL результатов, обновлённые записи, отчёт сводки |
| `sync` | `... sync --config configs\example.yaml [--requirements-path FILE] [--budget-seconds N] [--force]`; полный повторный просмотр источников | Версии, результаты этапов и записи PostgreSQL |
| `db doctor`, `db status` | `... db_doctor --config configs\example.yaml`; read-only проверка подключения или состояния схемы | JSON-диагностика |
| `db export` | `... db_export --config configs\example.yaml --output snapshot.json` | Версионный полный snapshot всех статусов и provenance |
| `db export-approved` | `... db_export_approved --config configs\example.yaml --output DIR --expected-schema eduagent --expected-run-ids ID[,ID]` | Отдельный JSON/JSONL/CSV approved export |
| `education features` | `... education_features --config configs\example.yaml --output features.json` | Количественный описательный отчёт по approved записям |
| `education graph` | `... education_graph --config configs\example.yaml --output graph.json [--minimum-similarity 0.8] [--persist/--no-persist]` | Направленные prerequisite/concept рёбра |
| `education gaps` | `... education_gaps --config configs\example.yaml --output gaps.json [--minimum-topic-count 2]` | Предложения по темам и доказательствам пробелов |
| `education generate` | `... education_generate --config configs\example.yaml --topic "выбранная тема" [--subject ...] [--proposal-file FILE --proposal-id ID] [--request-id ID]` | Генерация, анализ, модерация, запись и журнал результата |
| `config_validate` | `... config_validate --config configs\teacher_demo.yaml` | Сообщение о валидности YAML и типов |
| `ai_doctor` | `... ai_doctor --config configs\example.yaml [--connect] [--test-request]` | Проверка Ollama; `--test-request` отправляет короткий inference запрос |
| `db_init`, `db_import` | `... db_init --config ... [--create-schema]`; `... db_import --config ... --input snapshot.json` | Изменяющие операции; не запускайте против конкурсной БД без разрешённой схемы/backup |

В таблице `...` означает префикс `.\.venv\Scripts\python.exe -m eduagent.entrypoints`. Например:

```powershell
$env:PYTHONPATH = 'src'
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -m eduagent.entrypoints extract --config configs\example.yaml
.\.venv\Scripts\python.exe -m eduagent.entrypoints analyze --config configs\example.yaml --limit 1
```

Для `sync`, модерации, анализа, OCR/ASR/Vision и генерации нужны заранее настроенные модель/инструменты, данные и (для соответствующих команд) БД. Запуск приложения не скачивает модели и не устанавливает Python-пакеты.

## 6.11 Форматы результатов

Аналитическая строка содержит `id`, `subject`, `topic`, `content`, `annotation`, `media_description`, `lesson_type`, `key_concepts`, `prerequisites`, `learning_outcomes`, `difficulty`, `moderation_status`, `moderation_score`, `previous_ids`, `next_ids`, `is_generated`. Метаданные анализа отдельно хранят модель, digest, технический статус, структурную валидацию, полноту входного мультимодального покрытия, chunk coverage, provenance, ошибки/предупреждения и признаки необходимости ручной проверки. Эти поля не создают неподтверждённую уверенность.

`analyze` выгружает JSON, JSONL и CSV. `db export` — полный версионный snapshot PostgreSQL, включая отклонённые записи и историю. `db export-approved` — только проверенная approved selection для использования; не заменяет полный research dataset. Демонстрационный snapshot view сохраняет все 3 аналитические версии и 3 результата модерации a06, включая отклонение и прошлое решение, а approved export содержит только 1 текущую разрешённую запись. Примеры: [полный исследовательский набор](demo/results/research_dataset.json), [описание демо и истории](demo/README.md), [approved JSON](demo/results/approved_export/analysis.json), [approved JSONL](demo/results/approved_export/analysis.jsonl), [approved CSV](demo/results/approved_export/analysis.csv), [схема БД](docs/POSTGRES_SCHEMA.md).

## 6.12 Демонстрация и проверки

Для воспроизводимой host-приёмки доступных модулей используйте [Full Host Acceptance Suite](docs/HOST_ACCEPTANCE.md). Runner формирует независимый 29-материальный набор, сохраняет отчёты по стадиям и разделяет локальные, Ollama и PostgreSQL проверки. Sandbox checkpoint на 2026-12-12: 221 passed, 7 PostgreSQL/opt-in skipped, 0 failed; этот результат не является host PostgreSQL/E2E-приёмкой.

Для преподавателя достаточно открыть `START_HERE.html` и затем показать по порядку полный набор (одобренный и отклонённый), отдельную approved selection, сохранённый мультимодальный результат и сводку проверок. Этот сценарий демонстрирует состояние Module A, не весь конкурсный цикл.

Сохранённые исторические доказательства:

- PostgreSQL incremental acceptance: S01–S15 пройдены, SQL-инварианты 15/15; AI-границы этой приёмки заменялись deterministic doubles. Сводка включена в [demo/results/verification_summary.json](demo/results/verification_summary.json); подробный host протокол — в [POSTGRES_HOST_ACCEPTANCE.md](docs/POSTGRES_HOST_ACCEPTANCE.md).
- PostgreSQL acceptance: `docs/POSTGRES_HOST_ACCEPTANCE.md`.
- a06 — два материала, один approved и один rejected; реальный Ollama inference и OCR/Vision результаты сохранены. Исходный `e2e_report.json` остался `not_ready`: его release gate не пройден из-за качества записи/старой ошибки пути экспорта.
- Позднее проведённый read-only live export восстановления прошёл сверку snapshot и approved IDs. Его redacted selection включена в [approved export](demo/results/approved_export/analysis.json), а детали проверки — в [аудит](docs/FINAL_V04_RELEASE_AUDIT.md).
- Предыдущая точка до host acceptance harness: 215 passed, 11 skipped, 0 failed, 7 warnings; актуальный acceptance: 221 passed, 7 PostgreSQL/opt-in skipped, 0 failed, 7 warnings. Подробности см. `results/host_acceptance/20261212_host_acceptance_delivery/pytest_summary.json`. Исторический полный host pytest: 186 passed, 1 skipped, 0 failed; это отдельный старый отчёт и не результат текущего кода.
- После текущих изменений выполнены targeted regression tests для исправления аннотации, повтора физического media-artifact и отсутствующего явного подтверждения subject. Новые проверки не меняли PostgreSQL и не запускали полный E2E.
- Отдельный безопасный прогон текущего исходного кода на `demo/input/`: inventory — 3 файла и 0 ошибок; extract — 3 результата и 0 ошибок; group — 1 группа; prepare — 1 envelope. Без LLM, PostgreSQL, OCR/ASR/Vision и Docker. Сводка: [current source smoke](demo/results/current_source_smoke.json). Это не проверка standalone-сборки или автономности.

Подробные исторические host JSON и необработанные run-логи сохранены в рабочем репозитории, но не включены в review ZIP: пакет содержит только curated path-redacted демонстрационные результаты и сводки проверок. Весь набор доступных преподавателю результатов открыт через `START_HERE.html` и `demo/`.

Подробное разделение оригинального E2E gate и последующего экспорта описано в [аудите релиза](docs/FINAL_V04_RELEASE_AUDIT.md). Не интерпретируйте исторический успех отдельных проверок как подтверждение всей системы.

Кураторский `EduAgent_Review.zip` собирается командой `python scripts/build_review_archive.py`; внутри архива есть `ARCHIVE_CONTENTS.txt` с SHA-256 и размером каждого элемента. Он содержит исходники, основные документы, конфигурации, два targeted regression-файла и демонстрацию; исключает `.env`, полные необработанные логи, `.venv`, кэши, модели и незавершённый `offline_payload`. Архив проверен после распаковки в каталог с пробелами и кириллицей: все относительные ссылки открываются. Это проверка статического review-комплекта, не автономного исполнения агентов.

## 6.13 Известные ограничения

- **Качество аналитики:** LLM остаётся источником ошибок. В a06 аннотация рассказывала о синтезе фрагментов, а `subject` был `data science` без явного подтверждения в тексте. Текущий код заменяет такую process-аннотацию выдержкой из исходного текста, сохраняет неподтверждённое предложение в предупреждении, ставит `subject: unknown` и требует ручной проверки. Старый a06 JSON не изменён.
- **Мультимедиа и provenance:** текущий код сверяет фактические SHA-256 физических визуальных файлов, обрабатывает идентичные aliases один раз и сохраняет связи. Это подтверждено regression fixture; a06 исторически обработал два одинаковых aliases отдельно. Полная вложенная мультимодальная коллекция здесь заново не прогонялась.
- **Модерация:** техническое выполнение, решение `approved`/`rejected`/`needs_review` и полнота критериев различаются. Fail-closed сохраняется. Качество относительно методики не валидировано достаточно широким экспертным benchmark.
- **D18:** leave-one-feature-out — равновесная описательная абляция влияния признаков на сходство. Это не обученная/супервизируемая важность, не оценка причинности и не достаточное подтверждение критерия.
- **D19:** prerequisite evidence и DAG — только программная гипотеза о порядке; требуется экспертная проверка. В текущем demo нет сохранённого актуального образовательного графа.
- **D25–D27:** gap предложения — проверяемые гипотезы, тема генерируемого материала должна быть выбрана пользователем. a06 не содержит generated материала, поэтому сквозной D27 не подтверждён.
- **Форматы:** перечень поддерживаемых типов конечен; старый бинарный DOC, макросы и форматы вне перечня не заявлены. OCR/ASR/Vision и видео требуют внешних компонентов и их языковых/модельных файлов.
- **Производительность:** Скорость зависит от модели, CPU и набора данных; требование обработать набор за 120 минут отменено. Deadline/checkpoint остаются средствами надёжности, а не целевым ограничением производительности.
- **Поставка:** исходный setup частично проверен на текущем окружении; portable Python, offline wheelhouse, PyInstaller executables, Ollama runtime/model и лицензированный набор внешних средств не готовы. Проверки без интернета на чистой Windows и без прав администратора не выполнены.
- **Критерии:** полные D8–D30 отображены в матрице. Модули Б–Д, статистические отчёты D22–D23, full dashboard/API/app и финальная автономная поставка не реализованы.

## 6.14 Дальнейшее развитие

1. Повторно запустить targeted и stage regression после утверждения текущей модели/промпта; вручную оценить поля subject, topic, annotation и media_description на согласованной выборке.
2. Собрать модульные EXE, wheelhouse, portable Python и разрешённый комплект внешних файлов; проверить DLL/resources и установку offline на другом Windows x64.
3. Пройти сценарий второго компьютера ниже: путь с пробелами и кириллицей, отсутствие глобального Python/uv, запуск demo и CLI, loopback-модель, внешний PostgreSQL и DSN процесса.
4. Отдельно согласовать с преподавателем критерии модерации, словарь полей и экспертную методику проверки D18/D19.
5. Только отдельным утверждённым этапом планировать отсутствующие конкурсные модули.

**Подготовленный сценарий переносимости (ещё не выполнен):** на чистом Windows 10/11 x64 под обычной учётной записью, без установленного Python/uv, без интернета и Docker распаковать `EduAgent_Windows_Offline.zip` в `%USERPROFILE%\Documents\Проверка EduAgent 2027`. Открыть `START_HERE.html`, выполнить `Setup_Offline.cmd`, затем из корня проекта скрыто запросить DSN и проверить выделенную PostgreSQL-схему read-only командой `.offline_payload\app\agents\eduagent-db-doctor\eduagent-db-doctor.exe --config configs\teacher_demo.yaml`. Далее выполнить `Check_Environment.cmd`, проверить `.offline_payload\app\agents\eduagent-sync\eduagent-sync.exe --help` и, только для отдельно выданной тестовой схемы, `.offline_payload\app\agents\eduagent-sync\eduagent-sync.exe --config configs\teacher_demo.yaml --budget-seconds 300`. Сверить JSON/JSONL/CSV, повторный sync с нулём новых inference-запросов и отсутствие файлов вне распакованной папки. Путь специально содержит пробелы и кириллицу; администраторские права для обычного запуска не запрашивать. Сценарий пока нельзя исполнить: автономный архив не создан, поэтому этот текст не является доказательством переносимости.

## Материалы проекта

- [START_HERE.html](START_HERE.html) — просмотр сохранённых данных без установки.
- [Полная матрица критериев](docs/SCORING_MATRIX.md).
- [Архитектура](docs/ARCHITECTURE.md), [описание стека](docs/TECH_STACK.md), [статус разработки](docs/DEVELOPMENT_STATUS.md).
- [Конкурсное задание](docs/championship_13_187_39_99cd62156eaf6d0e6bd2aa2774ec78a0.docx), [матрица XLSX](docs/championship_13_187_39_8e8259e6ce50a898fe727ee9ae3e336f.xlsx), [инфраструктурный лист XLSX](docs/championship_13_187_39_fcbc6dff71985e4a3cc3ec00e2b09bd2.xlsx), [конспект экспертов](docs/Конспект.txt).
