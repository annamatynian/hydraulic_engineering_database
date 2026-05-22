"""
test_agent_log.py — тесты для src/agent/core/agent_log.py.

Покрывает:
  1. AgentLogEntry — Pydantic-модель: поля, типы, допустимые вердикты
  2. AgentLogWriter.write() — запись одной записи в jsonl-файл
  3. AgentLogWriter.write() — множественные записи, каждая на отдельной строке
  4. AgentLogWriter.read_all() — чтение обратно: round-trip
  5. AgentLogWriter — автосоздание директории
  6. AgentLogWriter — идемпотентность: повторный запуск дописывает, не перезаписывает
  7. Вердикты: допустимы только 'ok','hallucination','data_error','prompt_error','skip'
  8. Временная метка: ts генерируется автоматически и является валидным ISO-datetime
  9. Поля old_value / new_value / note — Optional, None допустим

Принципы (из правил проекта):
  - Нет внешних зависимостей (БД, API, PDF, файлы продакшена).
  - Тесты используют tmp_path (pytest fixture) — не реальный data/agent_logs/.
  - Граничные значения: пустой note, None-поля, все 5 вердиктов.
  - Тест проверяет КОНТРАКТ (что запись читается обратно корректно),
    не РЕАЛИЗАЦИЮ (не проверяет имя внутренней переменной).
  - SSOT: никакой логики форматирования внутри тестов — только вызов производственного кода.

Запуск:
    pytest tests/test_agent_log.py -v
"""

from __future__ import annotations

import json
import sys
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.agent.core.agent_log import AgentLogEntry, AgentLogWriter, VALID_VERDICTS


# ─── Вспомогательная фабрика ──────────────────────────────────────────────────

def make_entry(**kwargs) -> AgentLogEntry:
    """
    Создаёт минимально валидную запись лога с переопределением полей.
    Имитирует реальную запись агента: doc_id + field_name + verdict обязательны.
    """
    defaults = dict(
        doc_id="w_doc1",
        source_file="w_doc1.water.processed.json",
        agent_version="0.1.0",
        field_name="Ca_mg_l",
        verdict="ok",
        old_value=None,
        new_value=None,
        note=None,
    )
    defaults.update(kwargs)
    return AgentLogEntry(**defaults)


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 1: AgentLogEntry — модель данных
# ═══════════════════════════════════════════════════════════════════════════════

class TestAgentLogEntryModel:
    """AgentLogEntry — Pydantic-модель: поля, типы, допустимые вердикты."""

    def test_valid_minimal_entry(self):
        e = make_entry()
        assert e.doc_id == "w_doc1"
        assert e.field_name == "Ca_mg_l"
        assert e.verdict == "ok"

    def test_ts_auto_generated(self):
        # ts должен генерироваться автоматически при создании
        e = make_entry()
        assert e.ts is not None
        # Должен быть парсируемым как ISO datetime
        parsed = datetime.fromisoformat(e.ts)
        assert parsed.year >= 2025

    def test_ts_is_utc(self):
        # Проверяем что временная метка — UTC (не локальное время)
        e = make_entry()
        parsed = datetime.fromisoformat(e.ts)
        # Либо offset=UTC, либо строка содержит 'Z' или '+00:00'
        assert "Z" in e.ts or "+00:00" in e.ts or parsed.tzinfo is not None

    def test_all_valid_verdicts_accepted(self):
        # Все 5 допустимых вердикта должны проходить валидацию
        for v in VALID_VERDICTS:
            e = make_entry(verdict=v)
            assert e.verdict == v

    def test_invalid_verdict_rejected(self):
        with pytest.raises(ValidationError):
            make_entry(verdict="unknown")

    def test_invalid_verdict_typo_rejected(self):
        with pytest.raises(ValidationError):
            make_entry(verdict="OK")  # регистр важен

    def test_optional_fields_accept_none(self):
        e = make_entry(old_value=None, new_value=None, note=None)
        assert e.old_value is None
        assert e.new_value is None
        assert e.note is None

    def test_optional_fields_accept_values(self):
        e = make_entry(old_value="85.0", new_value="171.0", note="цитата не совпадает")
        assert e.old_value == "85.0"
        assert e.new_value == "171.0"
        assert e.note == "цитата не совпадает"

    def test_optional_fields_accept_empty_string_note(self):
        # Пустая строка note допустима (агент может не оставить комментарий)
        e = make_entry(note="")
        assert e.note == ""

    def test_doc_id_required(self):
        with pytest.raises((ValidationError, TypeError)):
            AgentLogEntry(
                source_file="x.json",
                agent_version="0.1.0",
                field_name="Ca_mg_l",
                verdict="ok",
            )

    def test_field_name_required(self):
        with pytest.raises((ValidationError, TypeError)):
            AgentLogEntry(
                doc_id="w_doc1",
                source_file="x.json",
                agent_version="0.1.0",
                verdict="ok",
            )

    def test_verdict_required(self):
        with pytest.raises((ValidationError, TypeError)):
            AgentLogEntry(
                doc_id="w_doc1",
                source_file="x.json",
                agent_version="0.1.0",
                field_name="Ca_mg_l",
            )

    def test_all_verdict_literals(self):
        # Проверяем константу VALID_VERDICTS содержит ровно 6 значений (engineer_question добавлен в W-ENG-1/W-ENG-2)
        assert set(VALID_VERDICTS) == {
            "ok", "hallucination", "data_error", "prompt_error", "skip", "engineer_question"
        }


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 2: AgentLogWriter.write() — запись в jsonl-файл
# ═══════════════════════════════════════════════════════════════════════════════

class TestAgentLogWriterWrite:
    """AgentLogWriter.write() — запись одной и нескольких записей."""

    def test_write_creates_file(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        entry = make_entry()
        writer.write("w_doc1", entry)
        log_file = tmp_path / "w_doc1.agent.jsonl"
        assert log_file.exists()

    def test_write_file_naming_convention(self, tmp_path: Path):
        # Имя файла: {stem}.agent.jsonl — не .json, не .log
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc3", make_entry(doc_id="w_doc3"))
        assert (tmp_path / "w_doc3.agent.jsonl").exists()

    def test_write_single_line_valid_json(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        entry = make_entry(verdict="hallucination", old_value="85.0", new_value="171.0")
        writer.write("w_doc1", entry)

        lines = (tmp_path / "w_doc1.agent.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        parsed = json.loads(lines[0])
        assert parsed["verdict"] == "hallucination"
        assert parsed["old_value"] == "85.0"
        assert parsed["new_value"] == "171.0"

    def test_write_multiple_entries_separate_lines(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        entries = [
            make_entry(field_name="Ca_mg_l",  verdict="ok"),
            make_entry(field_name="Fe_mg_l",  verdict="hallucination"),
            make_entry(field_name="Mn_mg_l",  verdict="skip"),
        ]
        for e in entries:
            writer.write("w_doc1", e)

        lines = (tmp_path / "w_doc1.agent.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3
        # Каждая строка — валидный JSON
        for line in lines:
            obj = json.loads(line)
            assert "verdict" in obj
            assert "field_name" in obj

    def test_write_appends_not_overwrites(self, tmp_path: Path):
        # КРИТИЧНО: повторный вызов write() дописывает, не перезаписывает
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry(field_name="Ca_mg_l", verdict="ok"))
        writer.write("w_doc1", make_entry(field_name="Fe_mg_l", verdict="skip"))

        lines = (tmp_path / "w_doc1.agent.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2

    def test_write_all_required_fields_present(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry())

        obj = json.loads((tmp_path / "w_doc1.agent.jsonl").read_text(encoding="utf-8"))
        # Все обязательные поля по схеме AgentLog
        for field in ("ts", "doc_id", "source_file", "agent_version",
                      "field_name", "verdict"):
            assert field in obj, f"Поле '{field}' отсутствует в jsonl-записи"

    def test_write_optional_null_fields_present(self, tmp_path: Path):
        # old_value / new_value / note должны присутствовать даже если None
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry())

        obj = json.loads((tmp_path / "w_doc1.agent.jsonl").read_text(encoding="utf-8"))
        assert "old_value" in obj
        assert "new_value" in obj
        assert "note" in obj

    def test_write_different_docs_separate_files(self, tmp_path: Path):
        # Каждый doc_id → свой файл
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry(doc_id="w_doc1"))
        writer.write("w_doc7", make_entry(doc_id="w_doc7"))

        assert (tmp_path / "w_doc1.agent.jsonl").exists()
        assert (tmp_path / "w_doc7.agent.jsonl").exists()


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 3: AgentLogWriter.read_all() — чтение обратно (round-trip)
# ═══════════════════════════════════════════════════════════════════════════════

class TestAgentLogWriterReadAll:
    """read_all() — чтение лога и восстановление AgentLogEntry объектов."""

    def test_roundtrip_single_entry(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        original = make_entry(
            field_name="koliformni_ktj_100ml",
            verdict="data_error",
            old_value=">200",
            new_value=None,
            note="значение '>200' в документе, агент не может преобразовать",
        )
        writer.write("w_doc7", original)
        entries = writer.read_all("w_doc7")

        assert len(entries) == 1
        e = entries[0]
        assert e.field_name == "koliformni_ktj_100ml"
        assert e.verdict == "data_error"
        assert e.old_value == ">200"
        assert e.note == "значение '>200' в документе, агент не может преобразовать"

    def test_roundtrip_multiple_entries_order_preserved(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        fields = ["Ca_mg_l", "Fe_mg_l", "Mn_mg_l", "konduktivita_ms_m",
                  "koliformni_ktj_100ml", "ecoli_ktj_100ml", "tvrdost_mmol_l"]
        for f in fields:
            writer.write("w_doc1", make_entry(field_name=f, verdict="ok"))

        entries = writer.read_all("w_doc1")
        assert len(entries) == 7
        # Порядок записи сохраняется
        for i, e in enumerate(entries):
            assert e.field_name == fields[i]

    def test_read_all_nonexistent_file_returns_empty(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        entries = writer.read_all("w_doc_nonexistent")
        assert entries == []

    def test_read_all_returns_agent_log_entry_instances(self, tmp_path: Path):
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry())
        entries = writer.read_all("w_doc1")
        assert all(isinstance(e, AgentLogEntry) for e in entries)

    def test_roundtrip_all_verdicts(self, tmp_path: Path):
        # Все 5 вердиктов — round-trip
        writer = AgentLogWriter(log_dir=tmp_path)
        for v in VALID_VERDICTS:
            writer.write("w_doc1", make_entry(field_name=f"field_{v}", verdict=v))

        entries = writer.read_all("w_doc1")
        written_verdicts = {e.verdict for e in entries}
        assert written_verdicts == set(VALID_VERDICTS)

    def test_roundtrip_unicode_note(self, tmp_path: Path):
        # Чешские символы в note должны сохраняться корректно
        note = "Hodnota 'Fe' neodpovídá citaci: 0,0443 ≠ 85,0 mg/l"
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry(note=note))
        entries = writer.read_all("w_doc1")
        assert entries[0].note == note


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 4: AgentLogWriter — автосоздание директории
# ═══════════════════════════════════════════════════════════════════════════════

class TestAgentLogWriterDirCreation:
    """AgentLogWriter создаёт директорию автоматически, если её нет."""

    def test_auto_creates_nested_directory(self, tmp_path: Path):
        # Директория data/agent_logs/ не существует — создаётся при первом write()
        nested = tmp_path / "data" / "agent_logs"
        assert not nested.exists()
        writer = AgentLogWriter(log_dir=nested)
        writer.write("w_doc1", make_entry())
        assert nested.exists()
        assert (nested / "w_doc1.agent.jsonl").exists()

    def test_existing_directory_not_overwritten(self, tmp_path: Path):
        # Существующая директория с файлом — не затирается
        writer = AgentLogWriter(log_dir=tmp_path)
        writer.write("w_doc1", make_entry(field_name="Ca_mg_l", verdict="ok"))
        # Второй write() в ту же директорию
        writer.write("w_doc1", make_entry(field_name="Fe_mg_l", verdict="skip"))
        lines = (tmp_path / "w_doc1.agent.jsonl").read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2


# ═══════════════════════════════════════════════════════════════════════════════
# SECTION 5: интеграционные сценарии (реалистичные данные w_doc1)
# ═══════════════════════════════════════════════════════════════════════════════

class TestAgentLogRealWorldScenarios:
    """Реалистичные сценарии на основе w_doc1 (PR2512139, Ca=171, Fe=0.0443)."""

    def test_w_doc1_hallucination_ca(self, tmp_path: Path):
        """
        Сценарий: Ca в JSON = 85.0, но в документе цитата 'Ca mg/l 171' → 171.0.
        Агент классифицирует как hallucination и фиксирует правку.
        """
        writer = AgentLogWriter(log_dir=tmp_path)
        entry = make_entry(
            doc_id="w_doc1",
            source_file="w_doc1.water.processed.json",
            field_name="Ca_mg_l",
            verdict="hallucination",
            old_value="85.0",
            new_value="171.0",
            note="OCR: 'Ca mg/l 171', JSON содержал 85.0 — модель нарушила правило W2",
        )
        writer.write("w_doc1", entry)
        entries = writer.read_all("w_doc1")

        assert entries[0].verdict == "hallucination"
        assert entries[0].old_value == "85.0"
        assert entries[0].new_value == "171.0"

    def test_w_doc1_ok_fe(self, tmp_path: Path):
        """
        Сценарий: Fe = 0.0443, цитата найдена в OCR, классифицировано ok.
        """
        writer = AgentLogWriter(log_dir=tmp_path)
        entry = make_entry(
            doc_id="w_doc1",
            field_name="Fe_mg_l",
            verdict="ok",
            old_value=None,
            new_value=None,
            note=None,
        )
        writer.write("w_doc1", entry)
        entries = writer.read_all("w_doc1")
        assert entries[0].verdict == "ok"
        assert entries[0].old_value is None

    def test_w_doc7_prompt_error_koliformni(self, tmp_path: Path):
        """
        Сценарий: koliformni = 0.0 в JSON, но документ содержит '>200'.
        Цитата не найдена в OCR → prompt_error (правило W2b не сработало).
        """
        writer = AgentLogWriter(log_dir=tmp_path)
        entry = make_entry(
            doc_id="w_doc7",
            source_file="w_doc7.water.processed.json",
            field_name="koliformni_ktj_100ml",
            verdict="prompt_error",
            old_value="0.0",
            new_value=None,
            note="Документ: '>200 KTJ/100ml', цитата не найдена. Правило W2b не применено.",
        )
        writer.write("w_doc7", entry)
        entries = writer.read_all("w_doc7")
        assert entries[0].verdict == "prompt_error"

    def test_skip_when_parameter_not_measured(self, tmp_path: Path):
        """
        Сценарий: ecoli_ktj_100ml = None и цитата = None → параметр не измерялся.
        Агент должен пропустить (skip), не считать ошибкой.
        """
        writer = AgentLogWriter(log_dir=tmp_path)
        entry = make_entry(
            doc_id="w_doc8",
            field_name="ecoli_ktj_100ml",
            verdict="skip",
            note="Параметр отсутствует в протоколе — не измерялся",
        )
        writer.write("w_doc8", entry)
        entries = writer.read_all("w_doc8")
        assert entries[0].verdict == "skip"
