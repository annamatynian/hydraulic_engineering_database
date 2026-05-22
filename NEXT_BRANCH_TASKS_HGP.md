# Задачи следующей сессии: валидация HGP-верификатора (продолжение)

## Контекст

Проект: `D:\hydraulic_engineering_database` — HGP-агент верификации скважин.
Реализовано в текущей сессии: `src/agent/hgp/` (field_rules, verifier, physical_checks,
geo_verifier, orchestrator). Агент запускается командой:
```bat
python src/agent_run.py hgp <путь_к_json> --dry-run
```

## Исправленные баги в classifier.py (универсальные, касаются и water-агента)

1. `_extract_numbers`: пробел как тысячный разделитель ("29 930" → 29930.0)
2. `_is_value_consistent` lol_rule: `"=>"` ложно срабатывал как `">"` → теперь `(?<!=)>`
3. `_is_value_consistent` lod_rule: аналогично для `"<"`
4. `_is_value_consistent`: добавлена проверка json_value == num/k (k=2,3,4) — суммарное
   значение разбито на несколько скважин → не hallucination
5. `hgp/verifier._resolve_fields`: фильтрация alternative_values по anomaly_threshold —
   кадастральные номера (3350, 3351) не попадают в engineer_question

## Состояние батча на момент окончания сессии

| Документ | Статус | Результат |
|----------|--------|-----------|
| doc11.json | ✅ ЧИСТО | ok:10, skip:8 |
| doc12.json | ✅ ЧИСТО | ok:24, skip:48 |
| doc13.json | ✅ ЧИСТО | ok:37, skip:42 |
| doc15.json | ⏳ НЕ ЗАПУЩЕН | — |
| doc16.json | ⏳ НЕ ЗАПУЩЕН | — |
| doc9.json  | ⏳ НЕ ЗАПУЩЕН | — |
| Hradec_Králové_(LČR)_(HG-vrty)_PD.json | ⏳ НЕ ЗАПУЩЕН | — |
| doc_14.json | ✅ ранее | ok:32, skip:84 |

## Задачи следующей сессии

### 1. Завершить батч (приоритет 1)
Запустить оставшиеся документы:
```bat
python src/agent_run.py hgp data/processed/doc15.json --dry-run
python src/agent_run.py hgp data/processed/doc16.json --dry-run
python src/agent_run.py hgp data/processed/doc9.json --dry-run
python src/agent_run.py hgp "data/processed/Hradec_Králové_(LČR)_(HG-vrty)_PD.json" --dry-run
```
Для каждого: анализировать hallucination/data_error, исправлять баги верификатора.

### 2. Отчёт для Томаша (после чистого батча)
Создать `data/reports/agent/HGP_validation_summary.md` со сводкой по всем документам:
- Какие поля верифицируются надёжно
- Какие поля дают частые skip (нет в документах)
- Реальные data_error требующие проверки инженером

### 3. Возможные проблемы которые могут встретиться
- `doc9.json` — возможно не HGP-документ (в processed/ есть `doc9.json` без `.water.`),
  проверить структуру перед запуском
- `Hradec_Králové` — длинное имя файла, кавычки обязательны
- Новые форматы цитат могут дать hallucination → анализировать лог, не classifier

### 4. После чистого батча — улучшения верификатора
- Добавить синонимы для словацких документов (doc13 — словацкий язык, сейчас работает
  благодаря нечёткому поиску popis, но числовые поля могут иметь другие синонимы)
- Рассмотреть добавление `vydatnost_prumerna_m3_den` в HGP_FIELD_RULES (сейчас skip)

## Ключевые файлы

- `src/agent/hgp/field_rules.py` — правила полей
- `src/agent/hgp/verifier.py` — верификатор скважин
- `src/agent/hgp/physical_checks.py` — физические инварианты
- `src/agent/hgp/geo_verifier.py` — геологический профиль
- `src/agent/hgp/orchestrator.py` — оркестратор
- `src/agent/core/classifier.py` — универсальный классификатор (исправлен в этой сессии)
- `src/agent_run.py` — точка входа (добавлен hgp)

## Правила проекта (соблюдать строго)

- Редактирование файлов: только `Filesystem:edit_file`. Никаких копий на Linux.
- Перед объявлением ошибки парсера — проверить промпт.
- Не объявлять ошибку верификатора без доказательств из оригинала.
- `read_multiple_files` не использовать — зависает. Только последовательное чтение.
