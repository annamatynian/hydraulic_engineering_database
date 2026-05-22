"""
db_patch.py — Ручные исправления в SQLite БД без перепарсинга.

Используется когда:
  - JSON исправлен вручную после валидации
  - Нужно обновить конкретное поле не перегоняя весь документ
  - ingest.py пропускает документ из-за дублирования по file_hash

Принципы:
  - Каждое исправление логируется в ExtractionHistory (changed_by = "manual_patch")
  - Атомарность: одна транзакция на весь патч
  - Идемпотентность: повторный запуск патча безопасен (UPDATE не создаёт дубликаты)

Использование:
    python src/db_patch.py
    python src/db_patch.py --db db/test.db
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.db_schema import DEFAULT_DB


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(cur: sqlite3.Cursor, well_id: str, table: str, field: str,
         old_val: str | None, new_val: str | None, note: str = "") -> None:
    """Записывает исправление в ExtractionHistory."""
    cur.execute(
        """
        INSERT INTO ExtractionHistory
            (well_id, table_name, field_name, old_value, new_value,
             changed_by, model_version, pipeline_version, ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            well_id, table, field,
            old_val, new_val,
            "manual_patch" + (f": {note}" if note else ""),
            "n/a", "n/a", _now(),
        ),
    )


def apply_patches(db_path: str | Path) -> None:
    """
    Список патчей для ручного применения.
    Каждый патч — атомарная транзакция с логированием в ExtractionHistory.

    Добавляй новые патчи в конец списка. Уже применённые не удаляй —
    они идемпотентны (UPDATE по конкретному значению не вредит при повторе).
    """
    conn = sqlite3.connect(str(db_path))

    try:
        with conn:
            cur = conn.cursor()

            # ── ПАТЧ 2025-03-07 #001 ──────────────────────────────────────────
            # Документ: závěrečná zpráva včetně rozboru a vydatnosti.pdf
            # Скважина: ZSS 1 (Zlín – Sad Svobody)
            # Поле: narazena_hladina_m
            # Причина: Агент 1 пропустил TYP B формулировку из Technické zprávy
            #   za vrtné práce: "Při dovrtání do hloubky 88,5 m byla naražena zvodeň"
            # Исправление: добавлено значение 88,5 м

            well_id = "ZSS 1"
            old_val = "5,0; 18,0; 40,0; 65,0; 88,0"
            new_val = "5,0; 18,0; 40,0; 65,0; 88,0; 88,5"

            cur.execute(
                "SELECT narazena_hladina_m FROM Boreholes WHERE well_id = ?",
                (well_id,),
            )
            row = cur.fetchone()
            if row is None:
                print(f"[db_patch] ПРОПУЩЕН #001: well_id '{well_id}' не найден в Boreholes")
            elif row[0] == new_val:
                print(f"[db_patch] ПРОПУЩЕН #001: {well_id}.narazena_hladina_m уже содержит правильное значение")
            else:
                cur.execute(
                    "UPDATE Boreholes SET narazena_hladina_m = ? WHERE well_id = ?",
                    (new_val, well_id),
                )
                _log(cur, well_id, "Boreholes", "narazena_hladina_m",
                     old_val, new_val,
                     "TYP B: dovrtání 88,5m — пропущено агентом 1 (lost-in-the-middle)")
                print(f"[db_patch] ПРИМЕНЁН #001: {well_id}.narazena_hladina_m → {new_val!r}")

            # ── ПАТЧ 2026-03-07 #002 ──────────────────────────────────────────
            # Документ: HDZ Vyhodnocení Pardubice.pdf
            # Скважина: Studna na parc. č. 2400/1
            # Поле: vydatnost_max_ls
            # Статус: НЕ НУЖЕН — БД уже содержит vydatnost_max_ls = 3.22
            #   (ingested 2026-03-06, well_id = "Studna na parc. č. 2400/1")
            #   Патч написан для well_id = "studna" — не совпал с реальным ключом.
            #   Промпт v2_details.txt исправлен 2026-03-07 (правило ROZMEZÍ PRŮTOKU).
            #   JSON исправлен: vydatnost_max_ls = 3.22, well_id = "Studna na parc. č. 2400/1"
            #   JSON и БД полностью синхронизированы.

            # ── СЛЕДУЮЩИЙ ПАТЧ: добавляй здесь ───────────────────────────────
            # well_id = "..."
            # ...

        print("[db_patch] Все патчи применены успешно.")

    except sqlite3.Error as e:
        print(f"[db_patch] ОШИБКА — транзакция откатана: {e}")
        raise
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Ручные патчи для SQLite БД без перепарсинга",
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB,
        help=f"Путь к SQLite БД (по умолчанию: {DEFAULT_DB})",
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        print(f"[db_patch] ОШИБКА: БД не найдена: {db_path}")
        return

    print(f"[db_patch] БД: {db_path}")
    apply_patches(db_path)


if __name__ == "__main__":
    main()
