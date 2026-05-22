"""
extract.py — Markdown-текст → Raw JSON через двухагентный конвейер.

Поток:
    Markdown (от parse_docling)
      → Агент 1 (v2_passport.txt)   → паспорт + уровни воды
      → shared_state                        → well_id + hloubka (якори)
      → Агент 2 (v2_details.txt)    → yields + pump_tests + geological_profile
      → merge + postprocess                → единый JSON

Самостоятельный запуск (тест на одном документе):
    set ANTHROPIC_API_KEY=your_key_here   # если provider=claude
    set GEMINI_API_KEY=your_key_here      # если provider=gemini
    python src/extract.py "Docs/závěrečná zpráva včetně rozboru a vydatnosti.pdf"

Вывод: JSON в консоль + data/processed/<stem>.json (merged)
        + data/processed/raw/<stem>.agent1.json
        + data/processed/raw/<stem>.agent2.json
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import yaml

# Пути
_ROOT              = Path(__file__).parent.parent
PROMPT_PATH        = _ROOT / "prompts" / "v2_extraction.txt"   # legacy (одиночный агент)
PROMPT_PASSPORT    = _ROOT / "prompts" / "v2_passport.txt"     # Агент 1: паспорт
PROMPT_DETAILS     = _ROOT / "prompts" / "v2_details.txt"      # Агент 2: детали
OUTPUT_DIR         = _ROOT / "data" / "processed"
CONFIG_PATH        = _ROOT / "config" / "thresholds.yaml"


def _load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _provider() -> str:
    cfg = _load_config()
    return cfg.get("provider", "gemini").lower()


def _gemini_model() -> str:
    cfg = _load_config()
    return cfg.get("gemini", {}).get("model", "gemini-2.5-flash")


def _claude_model() -> str:
    cfg = _load_config()
    return cfg.get("claude", {}).get("model", "claude-sonnet-4-6")


def _claude_max_tokens() -> int:
    cfg = _load_config()
    return cfg.get("claude", {}).get("max_tokens", 8096)


def _max_retries() -> int:
    cfg = _load_config()
    provider = _provider()
    return cfg.get(provider, {}).get("max_retries", 3)


def _retry_delay() -> int:
    cfg = _load_config()
    provider = _provider()
    return cfg.get(provider, {}).get("retry_delay_s", 5)


def load_prompt() -> str:
    """Загружает промпт из файла."""
    if not PROMPT_PATH.exists():
        raise FileNotFoundError(f"Промпт не найден: {PROMPT_PATH}")
    return PROMPT_PATH.read_text(encoding="utf-8")


def build_prompt(markdown_text: str) -> str:
    """
    Вставляет текст документа в промпт (legacy — одиночный агент).
    """
    template = load_prompt()
    if "{DOCUMENT_TEXT}" not in template:
        raise ValueError(
            "Промпт не содержит плейсхолдер {DOCUMENT_TEXT}.\n"
            f"Проверьте: {PROMPT_PATH}"
        )
    return template.replace("{DOCUMENT_TEXT}", markdown_text)


def _load_prompt_file(path: Path, placeholders: dict[str, str]) -> str:
    """
    Загружает промпт из файла и заполняет все плейсхолдеры.
    placeholders: {'{DOCUMENT_TEXT}': text, '{SHARED_STATE}': state_json}
    """
    if not path.exists():
        raise FileNotFoundError(f"Промпт не найден: {path}")
    template = path.read_text(encoding="utf-8")
    for key, value in placeholders.items():
        template = template.replace(key, value)
    return template


def _build_shared_state(passport_data: dict) -> str:
    """
    Строит JSON-строку с якорными данными от Агента 1 для передачи Агенту 2.

    Содержит для каждой скважины:
      - well_id          (якорь идентификации)
      - hloubka_vrtu_m   (стоп-линия глубины)
      - lokalita         (контекст для правильной привязки)
      - narazena_hladina_m, ustaljena_hladina_m

    WHY не весь passport: Агент 2 должен знать границы глубины и ID —
    но не все поля паспорта. Передача избыточных данных засоряет контекстное окно модели.
    """
    anchors = []
    for w in passport_data.get("wells") or []:
        anchors.append({
            "well_id":            w.get("well_id"),
            "hloubka_vrtu_m":     w.get("hloubka_vrtu_m"),
            "lokalita":           w.get("lokalita"),
            "narazena_hladina_m": w.get("narazena_hladina_m"),
            "ustaljena_hladina_m": w.get("ustaljena_hladina_m"),
        })
    return json.dumps({"wells": anchors}, ensure_ascii=False, indent=2)


def _call_api(
    prompt: str,
    provider: str,
    page_images: "dict[int, bytes] | None" = None,
    label: str = "",
) -> str:
    """
    Единый точка вызова API — маршрутизирует между Claude и Gemini.
    label: короткое имя для лога (например "[Agent1]", "[Agent2]").
    """
    print(
        f"[extract] {label} Запрос к {provider.upper()} "
        f"({len(prompt)} символов промпта)...",
        flush=True,
    )
    if provider == "claude":
        return call_claude(prompt, page_images=page_images)
    else:
        return call_gemini(prompt, page_images=page_images)


def _merge_agent_results(passport: dict, details: dict) -> dict:
    """
    Объединяет результаты двух агентов в единый dict.

    Стратегия:
    - База — passport (document + паспортные поля wells[])
    - Для каждого well_id из passport — ищем соответствие в details
      и заполняем yields, pump_tests, geological_profile.
    - Если агент 2 не нашёл well_id — поля остаются пустыми списками / null.
    - document берётся из passport (агент 1 видел документ целиком).
    """
    # Индекс details по well_id для O(1) поиска
    details_index: dict[str, dict] = {}
    for w in details.get("wells") or []:
        wid = w.get("well_id")
        if wid:
            details_index[wid] = w

    merged_wells = []
    for pw in passport.get("wells") or []:
        wid = pw.get("well_id")
        dw  = details_index.get(wid, {})

        merged = dict(pw)  # паспортные поля — основа
        merged["yields"]             = dw.get("yields") or {}
        merged["pump_tests"]          = dw.get("pump_tests") or []
        merged["geological_profile"]  = dw.get("geological_profile") or []

        if not dw:
            print(
                f"[extract] [MERGE] {wid}: Агент 2 не вернул данные — "
                f"yields/pump_tests/geological_profile остаются пустыми",
                flush=True,
            )

        merged_wells.append(merged)

    return {
        "document": passport.get("document") or {},
        "wells":    merged_wells,
    }


def call_claude(prompt: str, page_images: dict[int, bytes] | None = None) -> str:
    """
    Вызывает Claude API (Anthropic) с текстовым промптом.
    Поддерживает vision: передаёт PNG-страницы как image блоки.
    Повторяет при временных ошибках (max_retries из thresholds.yaml).
    """
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "Переменная ANTHROPIC_API_KEY не установлена.\n"
            "Windows: set ANTHROPIC_API_KEY=your_key_here\n"
            "Linux/Mac: export ANTHROPIC_API_KEY=your_key_here"
        )

    try:
        import anthropic
        import base64
    except ImportError:
        raise RuntimeError("anthropic не установлен: pip install anthropic")

    model      = _claude_model()
    max_tokens = _claude_max_tokens()
    retries    = _max_retries()
    delay      = _retry_delay()
    client     = anthropic.Anthropic(api_key=api_key)

    print(f"[extract] Модель: {model}", flush=True)

    # Строим содержимое сообщения
    # Claude API: content — список блоков text / image
    content: list = [{"type": "text", "text": prompt}]
    if page_images:
        for page_idx, png_bytes in sorted(page_images.items()):
            b64 = base64.standard_b64encode(png_bytes).decode("ascii")
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": b64,
                },
            })
        print(f"[extract] +{len(page_images)} PNG стр. переданы Claude Vision", flush=True)

    for attempt in range(1, retries + 1):
        try:
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                temperature=0.0,  # WHY: детерминированность — исключает reasoning drift
                messages=[{"role": "user", "content": content}],
            )
            return response.content[0].text.strip()
        except Exception as e:
            if attempt < retries:
                print(
                    f"[extract] Попытка {attempt}/{retries} — ошибка: {e}. "
                    f"Повтор через {delay} с...",
                    file=sys.stderr,
                    flush=True,
                )
                time.sleep(delay)
            else:
                raise RuntimeError(
                    f"Claude API недоступен после {retries} попыток: {e}"
                ) from e

    raise RuntimeError("Unreachable")  # для mypy


def call_gemini(prompt: str, page_images: dict[int, bytes] | None = None) -> str:
    """
    Вызывает Gemini API с текстовым промптом.
    Gemini получает текст (Markdown от Docling), не байты PDF.
    Повторяет при временных ошибках (max_retries из thresholds.yaml).
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise EnvironmentError(
            "Переменная GEMINI_API_KEY не установлена.\n"
            "Windows: set GEMINI_API_KEY=your_key_here\n"
            "Linux/Mac: export GEMINI_API_KEY=your_key_here"
        )

    try:
        from google import genai
        from google.genai import types
    except ImportError:
        raise RuntimeError("google-genai не установлен: pip install google-genai")

    # WHY: google-genai использует httpx который на Windows читает
    # кодировку из locale. Единственный надёжный способ — установить
    # переменную до инициализации httpx-транспорта внутри genai.Client.
    import os as _os
    _os.environ["PYTHONIOENCODING"] = "utf-8"
    # Патчим стандартный кодек httpx через переменную окружения
    # которую читает urllib3/httpcore при старте
    _os.environ["LANG"] = "en_US.UTF-8"
    _os.environ["LC_ALL"] = "en_US.UTF-8"

    model    = _gemini_model()
    retries  = _max_retries()
    delay    = _retry_delay()
    client   = genai.Client(api_key=api_key)

    print(f"[extract] Модель: {model}", flush=True)

    for attempt in range(1, retries + 1):
        try:
            # WHY: page_images — PNG сканов с плохим OCR для Vision-fallback
            parts: list = [types.Part.from_text(text=prompt)]
            if page_images:
                for page_idx, png_bytes in sorted(page_images.items()):
                    parts.append(
                        types.Part.from_bytes(
                            data=png_bytes,
                            mime_type="image/png",
                        )
                    )
                print(f"[extract] +{len(page_images)} PNG стр. переданы Gemini Vision", flush=True)
            response = client.models.generate_content(
                model=model,
                contents=parts,
                config=types.GenerateContentConfig(
                    temperature=0.0,  # WHY: детерминированность — исключает reasoning drift
                    # seed не используем в production: фиксированный seed при застрявшей
                    # задаче гарантирует повторение той же ошибки (статья MLM 2026-03-21)
                ),
            )
            return response.text.strip()
        except Exception as e:
            if attempt < retries:
                # WHY: читаем retryDelay из ответа 429 — Gemini указывает
                # точное время ожидания. Игнорировать его и ждать 5с = сжигать квоту.
                actual_delay = delay
                err_str = str(e)
                if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                    import re as _re
                    m = _re.search(r"retryDelay.*?'(\d+)s'", err_str)
                    if m:
                        actual_delay = int(m.group(1)) + 2  # +2с запас
                    else:
                        actual_delay = 65  # безопасный дефолт при 429
                print(
                    f"[extract] Попытка {attempt}/{retries} — ошибка: {e}. "
                    f"Повтор через {actual_delay} с...",
                    file=sys.stderr,
                    flush=True,
                )
                time.sleep(actual_delay)
            else:
                raise RuntimeError(
                    f"Gemini API недоступен после {retries} попыток: {e}"
                ) from e

    raise RuntimeError("Unreachable")  # для mypy


# Поля которые модель иногда галлюцинирует — не существуют в схеме Parameters2.
# WHY: даже при явном запрете в промпте модель достраивает «логически ожидаемые»
# поля (напр. vydatnost_max_m3_den = vydatnost_max_ls × 86.4).
# Удаляем их из yields жёстко в коде — надёжнее любого промпта.
_YIELDS_FORBIDDEN: set = {
    "vydatnost_max_m3_den",        # не в Parameters2 — модель вычисляет max_ls × 86.4
    "vydatnost_max_m3_den_quote",  # сопутствующий _quote
}

# Эталонная структура yields — все поля которые должны присутствовать.
# WHY: Gemini стабильно пропускает редко заполняемые поля (vydatnost_max_ls и др.).
# Промптовые инструкции не помогают — модель генерирует JSON потоком и не
# возвращается назад. Единственно надёжное решение — постпроцессинг в коде.
_YIELDS_DEFAULTS: dict = {
    "vydatnost_prumerna_ls":       None,
    "vydatnost_prumerna_ls_quote": None,
    "vydatnost_prumerna_m3_den":       None,
    "vydatnost_prumerna_m3_den_quote": None,
    "vydatnost_max_ls":       None,
    "vydatnost_max_ls_quote": None,
    "vydatnost_max_m3_mes":       None,
    "vydatnost_max_m3_mes_quote": None,
    "vydatnost_max_m3_rok":       None,
    "vydatnost_max_m3_rok_quote": None,
}

_WELL_DEFAULTS: dict = {
    "well_id":                          None,
    "typ_studny":                       None,
    "lokalita":                         None,
    "hloubka_vrtu_m":                   None,
    "hloubka_vrtu_m_quote":             None,
    "vystroj_material":                 None,
    "vystroj_dimenze_mm":               None,
    "perforace_vypaznice":              None,
    "zhlavi_typ":                       None,
    "zhlavi_material":                  None,
    "narazena_hladina_m":               None,
    "narazena_hladina_m_quote":         None,
    "ustaljena_hladina_m":              None,
    "ustaljena_hladina_m_quote":        None,
    "doporucena_hloubka_cerpadla_m":       None,
    "doporucena_hloubka_cerpadla_m_quote": None,
    "yields":      {},
    "pump_tests":  [],
    "geological_profile": [],
}

_PUMP_TEST_DEFAULTS: dict = {
    "datum_zkousky":          None,
    "typ_zkousky":            None,
    "staticka_hladina_m":     None,
    "staticka_hladina_m_quote": None,
    "snizeni_max_m":          None,
    "snizeni_max_m_quote":    None,
    "hladina_po_zk_m":        None,
    "hladina_po_zk_m_quote":  None,
    "doba_zkousky_min":       None,
    "doba_zkousky_min_quote": None,
    "cerpadlo_hloubka_m":       None,
    "cerpadlo_hloubka_m_quote": None,
    "cerpadlo_prutok_m3_h":       None,
    "cerpadlo_prutok_m3_h_quote": None,
    "cerpadlo_prutok_ls":       None,
    "cerpadlo_prutok_ls_quote": None,
    "hodnoceni":   None,
    "time_series": [],
}

_GEO_LAYER_DEFAULTS: dict = {
    "hloubka_od_m": None,
    "hloubka_do_m": None,
    "popis":        None,
    "material_typ": None,
}


def _fill_schema_defaults(data: dict) -> dict:
    """Дополняет все объекты wells[] недостающими полями до null.

    WHY: Gemini пропускает поля с null-значениями (vydatnost_max_ls и др.).
    Промпт не решает проблему — модель генерирует JSON потоком.
    Эта функция — единственно надёжный способ гарантировать полноту схемы.
    Вызывается сразу после parse_json(), до любой другой обработки.
    """
    missing_log: list[str] = []

    for well in data.get("wells") or []:
        wid = well.get("well_id", "?")

        # Поля верхнего уровня
        for key, default in _WELL_DEFAULTS.items():
            if key not in well:
                well[key] = default
                missing_log.append(f"{wid}.{key}")

        # yields — сначала удаляем запрещённые поля, потом добавляем defaults
        yields = well.get("yields") or {}
        for key in _YIELDS_FORBIDDEN:
            if key in yields:
                print(f"[extract] [SCHEMA-STRIP] {wid}.yields.{key} удалено (не в схеме)", flush=True)
                del yields[key]
        for key, default in _YIELDS_DEFAULTS.items():
            if key not in yields:
                yields[key] = default
                missing_log.append(f"{wid}.yields.{key}")
        well["yields"] = yields

        # pump_tests
        for j, pt in enumerate(well.get("pump_tests") or []):
            for key, default in _PUMP_TEST_DEFAULTS.items():
                if key not in pt:
                    pt[key] = default
                    missing_log.append(f"{wid}.pump_tests[{j}].{key}")

        # geological_profile
        for k, layer in enumerate(well.get("geological_profile") or []):
            for key, default in _GEO_LAYER_DEFAULTS.items():
                if key not in layer:
                    layer[key] = default
                    missing_log.append(f"{wid}.geological_profile[{k}].{key}")

    if missing_log:
        print(f"[extract] [SCHEMA-FILL] Дополнено {len(missing_log)} отсутствующих полей:",
              flush=True)
        for m in missing_log:
            print(f"  + {m} = null", flush=True)

    return data


def parse_json(raw: str) -> dict:
    """
    Парсит JSON из ответа Gemini.
    Обрабатывает markdown-обёртку ```json ... ``` если модель её добавила.
    """
    text = raw.strip()
    # Убираем ```json ... ``` или ``` ... ```
    if text.startswith("```"):
        lines = text.split("\n")
        # Убираем первую строку (```json или ```) и последнюю (```)
        start = 1
        end   = len(lines) - 1 if lines[-1].strip() == "```" else len(lines)
        text  = "\n".join(lines[start:end])
    return json.loads(text)


def extract_from_markdown(
    markdown_text: str,
    *,
    source_filename: str = "unknown",
    save_output: bool = True,
    source_text: str = "",
    page_images: "dict[int, bytes] | None" = None,
) -> dict:
    """
    Основная функция: Markdown → dict (двухагентный конвейер).

    Поток:
      Агент 1 (Паспорт):  документ → well_id + hloubka + уровни воды
      shared_state:        якоря от Агента 1
      Агент 2 (Детали):   документ + shared_state → yields + pump_tests + geo
      Объединение:         passport + details → единый dict
    """
    provider = _provider()
    stem     = Path(source_filename).stem

    # ── Агент 1: Паспорт ──────────────────────────────────────────────────────
    print("\n[extract] ═══ АГЕНТ 1: Паспорт + уровни воды ═══", flush=True)
    prompt1 = _load_prompt_file(
        PROMPT_PASSPORT,
        {"{DOCUMENT_TEXT}": markdown_text},
    )
    raw1 = _call_api(prompt1, provider, page_images=page_images, label="[Agent1]")
    print("\n── AGENT1 RAW (первые 1000 символов) ──────────────────────")
    print(raw1[:1000])
    print("───────────────────────────────────────────────────────────\n")
    passport = parse_json(raw1)
    print(f"[extract] Агент 1 JSON валидный. Скважин: {len(passport.get('wells') or [])}")
    for w in passport.get("wells") or []:
        print(f"  → {w.get('well_id')} | hloubka={w.get('hloubka_vrtu_m')} m")

    # ── Shared state: якорные данные для Агента 2 ─────────────────────────────
    shared_state_json = _build_shared_state(passport)
    print(f"[extract] Shared state: {shared_state_json[:300]}...")

    # ── Агент 2: Детали ───────────────────────────────────────────────────────
    print("\n[extract] ═══ АГЕНТ 2: Издатности + зkoušky + геология ═══", flush=True)
    prompt2 = _load_prompt_file(
        PROMPT_DETAILS,
        {
            "{DOCUMENT_TEXT}": markdown_text,
            "{SHARED_STATE}": shared_state_json,
        },
    )
    raw2 = _call_api(prompt2, provider, page_images=page_images, label="[Agent2]")
    print("\n── AGENT2 RAW (первые 1000 символов) ──────────────────────")
    print(raw2[:1000])
    print("───────────────────────────────────────────────────────────\n")
    details = parse_json(raw2)
    print(f"[extract] Агент 2 JSON валидный. Скважин: {len(details.get('wells') or [])}")

    # ── Объединение результатов ───────────────────────────────────────────────
    print("\n[extract] ═══ MERGE: Объединение двух агентов ═══", flush=True)
    data = _merge_agent_results(passport, details)
    print(f"[extract] Merge завершён. Итого скважин: {len(data.get('wells') or [])}")

    # ── Постобработка: дефолты + расчёты + quote-санитизация ─────────────────
    data = _fill_schema_defaults(data)

    from src.sanitize import convert_yield_units, enrich_narazena_hladina_typ_b
    from src.validate import _sanitize_quotes
    data = convert_yield_units(data)  # расчёт m3_mes/m3_rok + проверка пары ls/m3_den

    # TYP B страховка: дополняем narazena_hladina_m из технических zpráv
    # (агент 1 иногда пропускает «Při dovrtání do hloubky X m byla naražena zvodeň»
    # когда фраза находится в отдельной секции далеко от основного текста)
    if source_text:
        data = enrich_narazena_hladina_typ_b(data, source_text)

    if source_text and "wells" in data:
        sanitize_warns: list[str] = []
        data["wells"] = [
            _sanitize_quotes(w, source_text, sanitize_warns)
            for w in data["wells"]
        ]
        for w in sanitize_warns:
            print(f"[extract] [QUOTE-SANITIZE] {w}")

    # ── Сохранение ────────────────────────────────────────────────────────────
    if save_output:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        raw_dir = OUTPUT_DIR / "raw" / "hydro"
        raw_dir.mkdir(parents=True, exist_ok=True)

        # Промежуточные ответы агентов — только для аудита/отладки
        (raw_dir / f"{stem}.agent1.json").write_text(
            json.dumps(passport, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (raw_dir / f"{stem}.agent2.json").write_text(
            json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # Промежуточный raw JSON (мёрж агентов, с _quote полями) — для аудита
        raw_file = raw_dir / f"{stem}.raw.json"
        raw_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[extract] Raw JSON (agent1+agent2 merged): {raw_file}")

        # Итоговый файл для валидации инженером — прямо в data/processed/
        out_file = OUTPUT_DIR / f"{stem}.json"
        out_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[extract] Итоговый JSON для валидации: {out_file}")

    return data


# ── Самостоятельный запуск ────────────────────────────────────────────────────

def _main(pdf_path_str: str) -> None:
    """
    Тест на одном PDF:
      PDF → parse_docling → sanitize → extract_from_markdown → JSON
    """
    from src.parse_docling import parse_pdf
    from src.sanitize import sanitize_for_prompt

    pdf_path = Path(pdf_path_str)
    if not pdf_path.exists():
        print(f"[ERROR] Файл не найден: {pdf_path}")
        sys.exit(1)

    print(f"[extract] Парсинг PDF: {pdf_path.name}")
    markdown_text, parser_used, page_images = parse_pdf(pdf_path)
    print(f"[extract] Парсер: {parser_used}, текст: {len(markdown_text)} символов")

    clean_text = sanitize_for_prompt(markdown_text, source=pdf_path.name)
    print(f"[extract] После санации: {len(clean_text)} символов")

    try:
        data = extract_from_markdown(
            clean_text,
            source_filename=pdf_path.name,
            save_output=True,
            source_text=clean_text,
            page_images=page_images,  # WHY: Vision-fallback для стр. с плохим OCR
        )
        wells = data.get("wells", [])
        print(f"[extract] Извлечено скважин: {len(wells)}")
        for w in wells:
            print(f"  - {w.get('well_id')} | hloubka={w.get('hloubka_vrtu_m')} m")
    except json.JSONDecodeError as e:
        print(f"[ERROR] Невалидный JSON от Gemini: {e}")
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUTPUT_DIR / "_raw_error.txt").write_text(
            "RAW RESPONSE:\n" + str(e),
            encoding="utf-8",
        )
        sys.exit(1)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Использование: python src/extract.py <path_to_pdf>")
        print('Пример: python src/extract.py "Docs/závěrečná zpráva včetně rozboru a vydatnosti.pdf"')
        sys.exit(1)
    _main(sys.argv[1])
