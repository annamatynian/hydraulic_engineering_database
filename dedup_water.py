"""
dedup_water.py — Удаление дубликатов из WaterAnalysisProtocols и WaterAnalysisSamples.

Логика: для каждого уникального (doc_id, cislo_protokolu) оставляет запись
с максимальным protocol_id (последний по времени ingestion_ts).
Все остальные протоколы и связанные с ними образцы удаляются.

Использование:
    python dedup_water.py                        # БД по умолчанию: db/hydro.db
    python dedup_water.py --db db/other.db       # другая БД
    python dedup_water.py --dry-run              # только показать что будет удалено
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DB = Path(__file__).parent / "db" / "hydro.db"


def _backup(db_path: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    backup_path = db_path.with_name(f"{db_path.stem}_backup_{ts}.db")
    shutil.copy2(db_path, backup_path)
    return backup_path


def find_duplicates(conn: sqlite3.Connection):
    """
    Возвращает (keep_ids, delete_ids, keep_rows).
    Критерий: для каждого (doc_id, cislo_protokolu) оставляем MAX(protocol_id).
    keep_rows включает source_filename из Documents.
    """
    keep_rows = conn.execute("""
        SELECT
            MAX(p.protocol_id)  AS keep_id,
            p.doc_id,
            p.cislo_protokolu,
            COUNT(*)            AS cnt,
            MAX(p.ingestion_ts) AS last_ts,
            d.source_filename
        FROM WaterAnalysisProtocols p
        LEFT JOIN Documents d ON d.doc_id = p.doc_id
        GROUP BY p.doc_id, p.cislo_protokolu
        ORDER BY d.source_filename
    """).fetchall()

    keep_ids   = [r[0] for r in keep_rows]
    all_ids    = [r[0] for r in conn.execute("SELECT protocol_id FROM WaterAnalysisProtocols")]
    delete_ids = [i for i in all_ids if i not in keep_ids]

    return keep_ids, delete_ids, keep_rows


def print_plan(conn: sqlite3.Connection, keep_ids, delete_ids, keep_rows) -> None:
    print("\n── ПЛАН ДЕДУПЛИКАЦИИ ─────────────────────────────────────────────────────────")

    print("\nОСТАВИТЬ (последние версии):")
    for r in keep_rows:
        cnt    = r[3]
        fname  = r[5] or "(нет в Documents)"
        marker = "  (единственная)" if cnt == 1 else f"  (из {cnt} дублей)"
        print(f"  id={r[0]:3d} | {fname:<35s} | {r[2]} | {r[4]}{marker}")

    if delete_ids:
        print(f"\nУДАЛИТЬ протоколов: {len(delete_ids)}  ->  ids={sorted(delete_ids)}")
        placeholders = ",".join(str(i) for i in delete_ids)
        sample_cnt = conn.execute(
            f"SELECT COUNT(*) FROM WaterAnalysisSamples "
            f"WHERE protocol_id IN ({placeholders})"
        ).fetchone()[0]
        print(f"УДАЛИТЬ образцов:   {sample_cnt}")
    else:
        print("\nДубликатов не найдено — БД чистая.")

    print("──────────────────────────────────────────────────────────────────────────────\n")


def dedup(db_path: Path, dry_run: bool = False) -> None:
    if not db_path.exists():
        print(f"[ERROR] БД не найдена: {db_path}")
        return

    conn = sqlite3.connect(str(db_path))

    keep_ids, delete_ids, keep_rows = find_duplicates(conn)
    print_plan(conn, keep_ids, delete_ids, keep_rows)

    if not delete_ids:
        conn.close()
        return

    if dry_run:
        print("[DRY-RUN] Изменения не применены.")
        conn.close()
        return

    # Бэкап перед изменением
    backup_path = _backup(db_path)
    print(f"Бэкап создан: {backup_path}")

    placeholders = ",".join(str(i) for i in delete_ids)

    try:
        with conn:
            r1 = conn.execute(
                f"DELETE FROM WaterAnalysisSamples WHERE protocol_id IN ({placeholders})"
            )
            r2 = conn.execute(
                f"DELETE FROM WaterAnalysisProtocols WHERE protocol_id IN ({placeholders})"
            )

        print(f"Удалено образцов:   {r1.rowcount}")
        print(f"Удалено протоколов: {r2.rowcount}")

        remaining = conn.execute("SELECT COUNT(*) FROM WaterAnalysisProtocols").fetchone()[0]
        samples   = conn.execute("SELECT COUNT(*) FROM WaterAnalysisSamples").fetchone()[0]
        print(f"\nИтог: {remaining} протоколов, {samples} образцов в БД.")
        print("[OK] Дедупликация завершена успешно.")

    except sqlite3.Error as e:
        print(f"[ERROR] Ошибка SQLite — транзакция откатана: {e}")

    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Дедупликация water-анализов в SQLite")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Путь к SQLite БД")
    parser.add_argument("--dry-run", action="store_true",
                        help="Только показать что будет удалено, не менять БД")
    args = parser.parse_args()

    dedup(Path(args.db), dry_run=args.dry_run)


if __name__ == "__main__":
    main()
