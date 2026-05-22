"""
agent_log.py — аудит-трейл агента верификации (jsonl-формат).

Каждый вызов агента по каждому полю фиксируется как одна строка jsonl.
Формат файла: data/agent_logs/{stem}.agent.jsonl
Одна строка = один JSON-объект (AgentLogEntry).

Почему jsonl, а не SQLite:
  - Нет миграций БД (минимальная зависимость от db_schema.py)
  - Легко читать/дебажить: tail -f, grep, cat
  - Append-only: нет риска повредить предыдущие записи
  - Переход в БД позже — тривиально (read_all() + bulk insert)

Вердикты (6 значений):
  ok                — значение верно, цитата найдена
  hallucination     — значение не совпадает с цитатой/OCR
  data_error        — данные реальные, но аномальные → Томашу
  prompt_error      — цитата не найдена → проблема в промпте
  skip              — параметр не измерялся (оба null)
  engineer_question — семантическая неоднозначность → решение инженера

Использование:
    writer = AgentLogWriter(log_dir=Path("data/agent_logs"))
    entry = AgentLogEntry(
        doc_id="w_doc1",
        source_file="w_doc1.water.processed.json",
        agent_version="0.1.0",
        field_name="Ca_mg_l",
        verdict="hallucination",
        old_value="85.0",
        new_value="171.0",
        note="OCR: 'Ca mg/l 171'",
    )
    writer.write("w_doc1", entry)
    entries = writer.read_all("w_doc1")
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, field_validator, model_validator


# ── Константы ─────────────────────────────────────────────────────────────────

VALID_VERDICTS = ("ok", "hallucination", "data_error", "prompt_error", "skip", "engineer_question")

VerdictType = Literal["ok", "hallucination", "data_error", "prompt_error", "skip", "engineer_question"]


# ── Модель данных ──────────────────────────────────────────────────────────────

class AgentLogEntry(BaseModel):
    """
    Одна запись аудит-трейла: одно поле, один документ, одно решение агента.

    Поля:
      ts            — ISO UTC datetime (генерируется автоматически)
      doc_id        — идентификатор документа (w_doc1, w_doc7, ...)
      source_file   — имя processed.json файла
      agent_version — версия агента (для отслеживания изменений)
      field_name    — имя поля (Ca_mg_l, Fe_mg_l, ...)
      verdict       — классификация (одно из VALID_VERDICTS)
      old_value     — значение до правки (str, чтобы сохранить ">200")
      new_value     — значение после правки (или None если не менялось)
      note          — объяснение решения агента
    """

    ts:            str
    doc_id:        str
    source_file:   Optional[str]   = None
    agent_version: Optional[str]   = None
    field_name:    str
    verdict:       VerdictType
    old_value:     Optional[str]   = None
    new_value:     Optional[str]   = None
    note:          Optional[str]   = None

    model_config = {"extra": "forbid"}

    def __init__(self, **data):
        # WHY: ts генерируется здесь, а не через default_factory в Field,
        # чтобы тест мог передать явное ts при необходимости.
        if "ts" not in data:
            data["ts"] = datetime.now(timezone.utc).isoformat()
        super().__init__(**data)

    @field_validator("verdict")
    @classmethod
    def _validate_verdict(cls, v: str) -> str:
        if v not in VALID_VERDICTS:
            raise ValueError(
                f"verdict={v!r} недопустим. Допустимые: {VALID_VERDICTS}"
            )
        return v


# ── Writer ─────────────────────────────────────────────────────────────────────

class AgentLogWriter:
    """
    Пишет и читает jsonl-файлы аудит-трейла.

    Один экземпляр на сессию агента.
    log_dir создаётся автоматически при первом write().

    Файлы: {log_dir}/{stem}.agent.jsonl
    """

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = Path(log_dir)

    def _log_path(self, stem: str) -> Path:
        """data/agent_logs/w_doc1.agent.jsonl"""
        return self.log_dir / f"{stem}.agent.jsonl"

    def write(self, stem: str, entry: AgentLogEntry) -> None:
        """
        Дописывает одну запись в конец jsonl-файла.
        Создаёт директорию и файл если не существуют.
        Режим 'a' гарантирует append-only (не перезаписывает).
        """
        self.log_dir.mkdir(parents=True, exist_ok=True)
        line = entry.model_dump_json()
        with open(self._log_path(stem), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def read_all(self, stem: str) -> list[AgentLogEntry]:
        """
        Читает все записи из jsonl-файла и возвращает список AgentLogEntry.
        Если файл не существует — возвращает пустой список.
        Порядок записей сохраняется (хронологический).
        """
        path = self._log_path(stem)
        if not path.exists():
            return []

        entries: list[AgentLogEntry] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            data = json.loads(line)
            entries.append(AgentLogEntry(**data))
        return entries
