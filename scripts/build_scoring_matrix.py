"""Build the scoring matrix from the original championship XLSX."""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs/championship_13_187_39_8e8259e6ce50a898fe727ee9ae3e336f.xlsx"
TARGET = ROOT / "docs/SCORING_MATRIX.md"

MODULES = {
    "А": "А — Сбор и предварительная обработка данных",
    "Б": "Б — Анализ и визуализация данных",
    "В": "В — Моделирование и прогнозирование",
    "Г": "Г — Интеграция и взаимодействие",
    "Д": "Д — Демонстрация и сопровождение",
}

# Evidence notes describe only the current implementation and saved results.
IMPLEMENTED = {
    8: ("Рекурсивный инвентарь и извлечение из локальных источников; source CLI.", "`eduagent sync`, `eduagent inventory`, `eduagent extract`; `src/eduagent/inventory.py`, `src/eduagent/extractors/`.", "`demo/input/`; `demo/results/current_source_smoke.json`; `demo/results/verification_summary.json`; `docs/FINAL_V04_RELEASE_AUDIT.md`.", "Текущий локальный прогон: inventory 3/0 ошибок, extract 3/0 ошибок, group 1, prepare 1; плюс исторический a06 и command help. Отдельный standalone EXE не собран.", "Проверен только базовый source pipeline на синтетических файлах; охват ограничен форматами и внешними средствами. Готовый исполняемый комплект не подтверждён.", "частично реализовано"),
    9: ("Аналитическая запись с subject, topic, content, annotation и metadata; process-аннотация заменяется выдержкой из исходного текста, неподтверждённый subject становится unknown с сохранением предложения в предупреждении.", "`eduagent analyze`; `src/eduagent/analysis.py`.", "`demo/results/research_dataset.json`; тесты `test_process_annotation_is_replaced_with_source_text_and_flagged_for_review`, `test_unmentioned_subject_is_marked_for_review_without_claiming_confidence`.", "Запись и конкретные сбои a06 подтверждены; текущая обработка проверена targeted regression; старый a06 результат не переписывался.", "Тема и другие значения модели требуют экспертной проверки. Лексическая проверка subject консервативна и не заменяет семантическую экспертную оценку.", "частично реализовано"),
    10: ("Методическая модерация с техническим статусом, решением допустимости и полнотой проверки в отдельных полях; fail-closed.", "`eduagent moderate`, `eduagent policy`; `src/eduagent/moderation.py`.", "`demo/results/research_dataset.json`; `docs/FINAL_V04_RELEASE_AUDIT.md`.", "a06 содержит реальные решения; подтверждены PostgreSQL сценарии. Качество соответствия решений методике ограничено.", "Нельзя трактовать технический успех как одобрение. Исторический синтетический benchmark показал низкое совпадение решений; правила не ослаблялись.", "частично реализовано"),
    11: ("Версионное PostgreSQL-хранилище, идемпотентность и раздельные full snapshot и approved export.", "`eduagent db status`, `eduagent db export`, `eduagent db export-approved`; `src/eduagent/storage/`.", "`demo/results/research_dataset.json`; `demo/results/approved_export/`; `demo/results/verification_summary.json`; `docs/POSTGRES_HOST_ACCEPTANCE.md`.", "PostgreSQL acceptance: 15/15 сценариев и 15/15 SQL-инвариантов; live read-only approved export сохранён.", "Приёмка проверяла контракты хранения; вызовы AI в acceptance заменялись deterministic doubles. Полные исходные host-логи оставлены в рабочем репозитории, curated summary включён в review-комплект.", "реализовано и подтверждено"),
    12: ("Повторное сканирование и синхронизация источников с сохранением идентичности и без дублирования записей.", "`eduagent sync`; `src/eduagent/storage/sync.py`, `src/eduagent/inventory.py`.", "`demo/results/verification_summary.json`; `docs/FINAL_V04_RELEASE_AUDIT.md`; `docs/POSTGRES_HOST_ACCEPTANCE.md`.", "S01–S15 acceptance passed; source/rescan сценарии проверены.", "AI границы acceptance использовали deterministic doubles; полный E2E не повторялся в текущей ревизии. Полный исходный acceptance JSON остаётся в рабочем репозитории.", "реализовано и подтверждено"),
    14: ("Extractors для TXT, Markdown, HTML, CSV, JSON, PDF, DOCX, PPTX, XLSX, изображений, аудио, видео и ZIP.", "`eduagent extract`; `src/eduagent/extractors/registry.py`.", "`demo/input/`; `docs/TECH_STACK.md`; `tests/`.", "Реальные документы и сохранённый E2E; targeted tests по затронутым форматам.", "Это конкретный список поддерживаемых обработчиков, а не гарантия всех расширений. Некоторые типы требуют внешние FFmpeg/FFprobe и языковые данные.", "частично реализовано"),
    15: ("OCR, ASR, Vision и provenance медиаартефактов; exact byte-identical aliases обрабатываются один раз с сохранением alias-связи.", "`eduagent enrich`; `src/eduagent/enrichment.py`, `src/eduagent/ocr.py`, `src/eduagent/asr.py`, `src/eduagent/provenance.py`.", "`demo/results/multimodal_a06.json`; тест `test_exact_duplicate_media_is_processed_once_and_keeps_alias_provenance`.", "Сохранённые реальные OCR/Vision/ASR результаты a06 и targeted regression; новый full multimodal E2E не запускался.", "Вложенность ограничена настройками рекурсивного извлечения. ASR и видео требуют недоступные в этой среде FFmpeg/FFprobe; обновлённый путь alias проверен на fixture.", "частично реализовано"),
    16: ("Экспорт аналитических записей и результатов модерации; полный исследовательский срез содержит одобренные и отклонённые материалы.", "`eduagent db export`; `eduagent analyze`; модели `src/eduagent/models.py`.", "`demo/results/research_dataset.json`; `demo/results/approved_export/analysis.json`.", "Содержимое двух материалов a06 и отдельный read-only approved export сверены с сохранённым snapshot.", "Approved selection — отдельная выборка для применения и не заменяет полный исследовательский dataset. В a06 нет generated material.", "частично реализовано"),
    18: ("Количественный leave-one-feature-out анализ изменения попарного сходства.", "`eduagent education features`; `src/eduagent/education.py`.", "`docs/ARCHITECTURE.md`; команда создаёт JSON-отчёт.", "Исходный алгоритм и формула изучены; свежий результат на представительном наборе не зафиксирован.", "Равные веса дают описательную unsupervised абляцию, а не supervised/causal важность признаков. D18 выполнен частично.", "частично реализовано"),
    19: ("Education Graph строит направленные prerequisite-to-outcome/concept связи между одобренными материалами.", "`eduagent education graph`; `src/eduagent/education.py`.", "`docs/ARCHITECTURE.md`; сохранённый граф в demo отсутствует.", "Реализация изучена; фактический граф на данных поставки не сохранён.", "Сходство и концептуальные зависимости сами по себе не доказывают предшествование в образовательной последовательности. Требуется экспертная проверка.", "частично реализовано"),
    21: ("Документация структуры БД и моделей данных.", "`docs/POSTGRES_SCHEMA.md`; `src/eduagent/models.py`.", "`docs/POSTGRES_SCHEMA.md`; `docs/SCORING_MATRIX.md`.", "Документы и схема просмотрены.", "Нет подтверждённого отчёта, который для каждого аналитического атрибута считает уникальные значения и частоты.", "частично реализовано"),
    22: ("Подсчёт уникальных значений, частот и топ-значений для признаков не реализован.", "Команды/модуля нет.", "Нет результата.", "Не реализовано.", "Не выдаётся за реализованный аналитический отчёт.", "не реализовано"),
    23: ("Сводная статистика длины текста и графические визуализации распределения не реализованы.", "Команды/модуля нет.", "Нет результата.", "Не реализовано.", "Статический просмотр demo не является конкурсным dashboard или отчётным агентом.", "не реализовано"),
    25: ("Gap Analysis предлагает темы по покрытию имеющихся approved материалов; выбор proposals пользовательский.", "`eduagent education gaps`; `src/eduagent/gap_analysis.py`.", "`docs/ARCHITECTURE.md`; результат предложения не сохранён в demo.", "Команда и код изучены; реальный интерактивный выбор темы в сохранённом E2E отсутствует.", "Порог покрытия — техническая эвристика, не установленный факт об учебной программе.", "частично реализовано"),
    26: ("Generation workflow требует тему от пользователя либо ID явно выбранного предложения.", "`eduagent education generate`; `src/eduagent/generation/workflow.py`.", "`docs/ARCHITECTURE.md`; реальный generated output в a06 отсутствует.", "Контракт CLI/параметров и workflow изучены; live генерация текущим контуром не подтверждена.", "Тему нельзя считать автоматически выбранной за пользователя. Сквозная генерация и модерация требуют отдельного доказательства.", "частично реализовано"),
    27: ("Существующий workflow проводит generated record через analysis/moderation и storage.", "`eduagent education generate`; `src/eduagent/generation/workflow.py`, `src/eduagent/storage/`.", "Сохранённый полный датасет `demo/results/research_dataset.json` сообщает, что a06 не содержит generated material.", "Код изучен; реальный generated record с результатом модерации не предъявлен.", "Не считать D27 подтверждённым по одному наличию workflow. Full dataset/export включает rejected, approved и generated записи, если они реально созданы.", "частично реализовано"),
    29: ("Документация содержит обзор Module A, но отдельный завершённый отчёт по модулю не подготовлен.", "README и `docs/FINAL_V04_RELEASE_AUDIT.md`.", "`README.md`; `docs/FINAL_V04_RELEASE_AUDIT.md`.", "Текстовые артефакты имеются; конкурсную полноту отдельного отчёта не подтверждали.", "Статус этого аспекта нельзя оценивать только по исходному коду.", "частично реализовано"),
    30: ("README, архитектура, аудит, схема БД, полная матрица и реальные примеры вместе описывают Module A.", "`README.md`; `docs/ARCHITECTURE.md`; `docs/POSTGRES_SCHEMA.md`; `demo/`.", "`README.md`; `docs/`; `demo/`.", "Документация создана; не оценивалась конкурсной коллегией.", "Профессиональная судейская оценка по шкале D31–D34 остаётся за судьями; D31–D34 — варианты шкалы D30, а не отдельные критерии.", "частично реализовано"),
    108: ("Архитектурная документация и описание существующей структуры/ролей агентов имеются.", "`docs/ARCHITECTURE.md`; обновлённый `README.md`.", "`docs/ARCHITECTURE.md`; `README.md`.", "Тексты доступны, сверены с текущими модулями.", "Описание не означает реализацию всех модулей конкурса.", "реализовано, проверка ограничена"),
    109: ("README содержит команды для существующих source CLI entry points.", "`README.md`; `src/eduagent/entrypoints.py`; `pyproject.toml`.", "`README.md`, разделы запусков; `Check_Environment.cmd`, `Start_Demo.cmd`, `Start_EduAgent.cmd`.", "Проверяются командные help и setup; не все отдельные EXE собраны.", "Инструкция документирует только реально существующие этапы Module A и не заявляет о B–D.", "реализовано, проверка ограничена"),
    110: ("Подготовлены developer/offline/standalone setup-механизмы, однако чистое автономное развёртывание не прошло end-to-end проверку.", "`scripts/setup.ps1`, `scripts/setup_offline.ps1`, `scripts/build_offline_payload.ps1`, `scripts/build_standalone.ps1`.", "`README.md`; `scripts/`; готового `offline_payload` нет.", "Developer setup частично проверен на исходной среде; второй Windows-компьютер и офлайн восстановление недоступны.", "Переносимость нельзя считать подтверждённой до получения бинарников/моделей, сборки и проверки на чистой Windows.", "частично реализовано"),
    112: ("Сохранённый a06 демонстрирует часть полного цикла Module A.", "`eduagent sync`; saved a06 E2E.", "`demo/results/verification_summary.json`; `docs/FINAL_V04_RELEASE_AUDIT.md`.", "Реальный E2E включает извлечение, анализ, модерацию, PostgreSQL и экспорт.", "Задание перечисляет весь цикл системы, включая модели/API/приложение; B–Г не реализованы. a06 gate остался not_ready.", "частично реализовано"),
    113: ("START_HERE и статические материалы позволяют коротко показать сохранённые результаты.", "`START_HERE.html`.", "`START_HERE.html`; `demo/`.", "Статическая страница подготовлена; полный 10-минутный сценарий не засекался.", "Не является демонстрацией полного цикла системы.", "частично реализовано"),
    114: ("Подготовлены материалы для пояснения реального состояния Module A.", "`START_HERE.html`; `README.md`.", "`START_HERE.html`; `demo/`.", "Содержимое и ссылки доступны без CDN; экспертная оценка выступления не проводилась.", "Судейская шкала D115–D118 относится к этому критерию.", "частично реализовано"),
    120: ("Главный README и Windows-команды запуска/проверки подготовлены.", "`README.md`; `Check_Environment.cmd`; `Start_Demo.cmd`; `Start_EduAgent.cmd`.", "`README.md`; файлы запуска в корне.", "Проверка команд продолжается; поставка не сертифицирована на чистой машине.", "Наличие инструкции не подтверждает полностью автономный запуск.", "реализовано, проверка ограничена"),
    121: ("Есть документация Module A; содержательные отчёты по всем модулям отсутствуют.", "`docs/`.", "`docs/FINAL_V04_RELEASE_AUDIT.md`; `docs/DEVELOPMENT_STATUS.md`.", "Модули B–D не реализованы.", "Не выдумывать отдельные отчёты по отсутствующим модулям.", "не реализовано"),
    122: ("Добавлены отдельные source entry points и командные Windows launcher для существующих команд.", "`src/eduagent/entrypoints.py`; `pyproject.toml`; `.cmd` в корне.", "`README.md`; `scripts/standalone_entry.py`.", "CLI mapping доступен; отдельные EXE не собраны и не проверены.", "Критерий готового запуска исполняемого файла не подтверждён.", "частично реализовано"),
    123: ("Runtime launchers не устанавливают пакеты и не скачивают модели; зависимости нужны заранее установленному окружению.", "`scripts/start_eduagent.ps1`; `scripts/setup_offline.ps1`.", "`README.md`; `scripts/`.", "Код launchers просмотрен; полный поставляемый комплект runtime ещё отсутствует.", "Конкурсное требование к готовым агентам без установки библиотек не подтверждено.", "частично реализовано"),
}


def build() -> str:
    book = load_workbook(SOURCE, read_only=True, data_only=True)
    sheet = book["Критерии оценки"]
    module = ""
    sections: dict[str, list[str]] = {name: [] for name in MODULES.values()}
    lines = [
        "# Матрица соответствия критериям чемпионата",
        "",
        "Источник: оригинальная книга `championship_13_187_39_8e8259e6ce50a898fe727ee9ae3e336f.xlsx`, лист «Критерии оценки». Формулировки и максимальные баллы перенесены из исходного XLSX. Всего по книге — 100 баллов; Module A — 22 балла.",
        "",
        "## Как читать статусы",
        "",
        "Статус описывает предъявленные сейчас реализацию и доказательства, а не гарантирует конкурсный балл. Наличие кода само по себе не засчитывается. `D20`, `D24`, `D28` — заголовки подразделов; `D31–D34` — варианты судейской шкалы для критерия `D30`; эти строки не являются самостоятельными аспектами и в таблицу критериев не включены.",
        "",
    ]
    module = ""
    for excel_row, row in enumerate(sheet.iter_rows(min_row=1, values_only=True), start=1):
        code = row[0] if len(row) > 0 else None
        if code in MODULES:
            module = MODULES[code]
            continue
        aspect_type = row[2] if len(row) > 2 else None
        formulation = row[3] if len(row) > 3 else None
        max_score = row[8] if len(row) > 8 else None
        if not (module and aspect_type in ("И", "С") and isinstance(formulation, str) and formulation.strip() and isinstance(max_score, (int, float))):
            continue
        implementation, command, evidence, verification, remarks, status = IMPLEMENTED.get(
            excel_row,
            ("В существующем проекте не найдено.", "Команда/модуль отсутствует.", "Пример результата отсутствует.", "Не проверялось: реализация не обнаружена.", "Новые конкурсные разделы в этой ревизии не создавались.", "не реализовано"),
        )
        sections[module].append(
            f"| D{excel_row} | {str(formulation).strip().replace('|', '\\|')} | {max_score:g} | {implementation} | {command} | {evidence} | {verification} | {remarks} | **{status}** |"
        )
    for name, rows in sections.items():
        lines += [
            f"## {name}",
            "",
            "| Код критерия | Требование (дословно из XLSX) | Макс. балл | Существующая реализация | Модуль или команда | Демонстрационный результат | Фактический уровень проверки | Замечания | Статус соответствия |",
            "|---|---|---:|---|---|---|---|---|---|",
            *rows,
            "",
        ]
    lines += [
        "## Вывод",
        "",
        "По текущим материалам подтверждены отдельные контракты Module A и фактические результаты ограниченного запуска. Полная автономная поставка и чистая Windows-переносимость не подтверждены. Модули B–D не реализованы. Максимальные баллы в таблицах — официальные веса критериев, а не обещание начисления этих баллов.",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    TARGET.write_text(build(), encoding="utf-8")
    print(f"Wrote {TARGET.relative_to(ROOT)}")
