"""
agent_run.py — CLI точка входа агента верификации.

Использование:
  # Один файл:
  python src/agent_run.py water data/processed/w_doc1.water.processed.json

  # Папка (все water processed.json):
  python src/agent_run.py water data/processed/

  # Dry-run (только отчёты, не писать в БД):
  python src/agent_run.py water data/processed/w_doc1.water.processed.json --dry-run

  # Указать БД явно:
  python src/agent_run.py water data/processed/ --db db/hydro.db
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

if sys.platform == "win32":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from src.agent.core.orchestrator import run_water_agent
from src.agent.hgp.orchestrator import run_hgp_agent
from src.db_schema import DEFAULT_DB


def _collect_hgp_files(target: Path) -> list[Path]:
    """Собирает doc_*.json (HGP обрабатывает не *.water.processed.json)."""
    if target.is_file():
        if target.suffix == ".json":
            return [target]
        print(f"[agent_run] WARN: '{target}' не .json файл", file=sys.stderr)
        return []
    if target.is_dir():
        files = sorted(f for f in target.glob("doc_*.json"))
        if not files:
            print(f"[agent_run] WARN: нет doc_*.json в {target}", file=sys.stderr)
        return files
    print(f"[agent_run] ОШИБКА: '{target}' не существует", file=sys.stderr)
    return []


def _collect_water_files(target: Path, force: bool = False) -> list[Path]:
    """Собирает все *.water.processed.json из файла или папки.
    force=True: принимает любой .json (для тестовых файлов).
    """
    if target.is_file():
        if target.name.endswith(".water.processed.json") or (force and target.suffix == ".json"):
            return [target]
        print(f"[agent_run] WARN: '{target}' не является *.water.processed.json",
              file=sys.stderr)
        return []
    if target.is_dir():
        files = sorted(target.glob("*.water.processed.json"))
        if not files:
            print(f"[agent_run] WARN: нет *.water.processed.json в {target}",
                  file=sys.stderr)
        return files
    print(f"[agent_run] ОШИБКА: '{target}' не существует", file=sys.stderr)
    return []


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Агент верификации water-документов",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Примеры:
  python src/agent_run.py water data/processed/w_doc1.water.processed.json
  python src/agent_run.py water data/processed/
  python src/agent_run.py water data/processed/ --dry-run
  python src/agent_run.py water data/processed/w_doc7.water.processed.json --db db/test.db
        """,
    )
    parser.add_argument(
        "agent_type",
        choices=["water", "hgp"],
        help="Тип агента: 'water' или 'hgp'",
    )
    parser.add_argument(
        "path",
        help="Путь к *.water.processed.json или папке с такими файлами",
    )
    parser.add_argument(
        "--db",
        default=DEFAULT_DB,
        help=f"Путь к SQLite БД (по умолчанию: {DEFAULT_DB})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Не писать в БД — только генерировать отчёты",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Обработать не более N файлов (например: --limit 2)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Принять любой .json (для тестовых файлов с нестандартным именем)",
    )
    args = parser.parse_args()

    target = Path(args.path)
    db     = Path(args.db)

    # HGP принимает обычные doc_*.json
    if args.agent_type == "hgp":
        files = _collect_hgp_files(target)
    else:
        files = _collect_water_files(target, force=args.force)

    if args.limit and len(files) > args.limit:
        print(f"[agent_run] --limit {args.limit}: обрабатываю первые {args.limit} из {len(files)} файлов")
        files = files[:args.limit]

    if not files:
        sys.exit(1)

    print(f"\n[agent_run] Агент: {args.agent_type} | "
          f"Файлов: {len(files)} | "
          f"БД: {db} | "
          f"dry_run: {args.dry_run}")
    print("=" * 60)

    results = []
    for f in files:
        if args.agent_type == "hgp":
            r = run_hgp_agent(f, db_path=db, dry_run=args.dry_run)
        else:
            r = run_water_agent(f, db_path=db, dry_run=args.dry_run)
        results.append(r)

    # Итоговый отчёт
    print("\n" + "=" * 60)
    print("[agent_run] ИТОГ:")
    ok_count     = sum(1 for r in results if r.ok and r.db_written)
    skipped      = sum(1 for r in results if r.has_data_errors or r.has_engineer_questions)
    with_prompts = sum(1 for r in results if r.has_prompt_errors)
    errors_total = sum(1 for r in results if not r.ok)

    for r in results:
        status = (
            "✓ DB"     if r.db_written else
            "⚠ SKIP"   if (r.has_data_errors or r.has_engineer_questions) else
            "✗ ERROR"  if not r.ok else
            "○ DRY"
        )
        print(f"  {status}  {r.stem}")

    print(f"\n  Записано в БД   : {ok_count}/{len(results)}")
    print(f"  Ожидают Томаша  : {skipped}")
    print(f"  Ошибки промпта  : {with_prompts}")
    print(f"  Технические ошибки: {errors_total}")
    print("=" * 60 + "\n")

    sys.exit(0 if errors_total == 0 else 1)


if __name__ == "__main__":
    main()
