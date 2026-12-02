import json
import logging
import os
import tempfile
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from memory_manager import MemoryManager
from translator import MODEL, validate_translation
from translate_file import run_translation


def test_validate_translation_preserves_tokens():
    source = "Hello {#NAME}<br/>\nThank you."
    valid, reason = validate_translation(source, "Здравейте {#NAME}<br/>\nБлагодаря.")
    assert valid, reason


def test_validate_translation_detects_missing_html():
    valid, reason = validate_translation("Hello<br/>world", "Здравей world")
    assert not valid
    assert reason == "HTML tags were changed or missing"


def test_validate_translation_detects_reordered_protected_tokens():
    valid, reason = validate_translation(
        "Hello {NAME}<br/>world",
        "Здравейте<br/>{NAME} свят",
    )
    assert not valid
    assert reason == "protected tokens were reordered"


def test_validate_translation_rejects_empty_translation():
    valid, reason = validate_translation("Hello", "  ")
    assert not valid
    assert reason == "translation is not text"


def test_memory_isolation_by_language_and_model():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "translations.json"
        memory = MemoryManager(path)
        memory.save("REF", "Hello", "Здравей", "Bulgarian", "model-a")

        assert memory.get("REF", "Hello", "Bulgarian", "model-a") == "Здравей"
        assert memory.get("REF", "Hello", "German", "model-a") is None


def test_save_many_writes_cache_once():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "translations.json"
        memory = MemoryManager(path)
        write_count = 0
        original_write = memory._write_memory

        def count_write(*args, **kwargs):
            nonlocal write_count
            write_count += 1
            original_write(*args, **kwargs)

        memory._write_memory = count_write
        memory.save_many([
            ("REF1", "Hello", "Здравей", "Bulgarian", "model-a"),
            ("REF2", "World", "Свят", "Bulgarian", "model-a"),
        ])

        assert write_count == 1
        assert memory.get("REF1", "Hello", "Bulgarian", "model-a") == "Здравей"
        assert memory.get("REF2", "World", "Bulgarian", "model-a") == "Свят"


def test_save_many_validates_all_entries_before_mutating_cache():
    with tempfile.TemporaryDirectory() as directory:
        memory = MemoryManager(Path(directory) / "translations.json")

        with pytest.raises(ValueError, match="cache source and translation must be text"):
            memory.save_many([
                ("REF1", "Hello", "Здравей", "Bulgarian", "model-a"),
                ("REF2", "World", None, "Bulgarian", "model-a"),
            ])

        assert memory.get("REF1", "Hello", "Bulgarian", "model-a") is None


def test_cache_write_retries_temporary_permission_error(monkeypatch, tmp_path):
    memory = MemoryManager(tmp_path / "translations.json")
    original_replace = os.replace
    replace_calls = 0

    def replace_with_temporary_lock(source, destination):
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 1:
            raise PermissionError("temporarily locked")
        original_replace(source, destination)

    def skip_retry_delay(delay):
        assert delay == 0.1

    monkeypatch.setattr("memory_manager.os.replace", replace_with_temporary_lock)
    monkeypatch.setattr("memory_manager.time.sleep", skip_retry_delay)

    memory.save("REF", "Hello", "Здравей", "Bulgarian", "model-a")

    assert replace_calls == 2
    assert memory.get("REF", "Hello", "Bulgarian", "model-a") == "Здравей"


def test_cache_migrates_to_language_map():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "translations.json"
        path.write_text(json.dumps({
            "REF": {"source": "Hello", "translation": "Здравей", "language": "Bulgarian", "model": "model-a"},
            "REF|Turkish|model-a|unused": {"source": "Hello", "translation": "Merhaba", "language": "Turkish", "model": "model-a"},
        }), encoding="utf-8")

        memory = MemoryManager(path)

        assert memory.get("REF", "Hello", "Bulgarian", "model-a") == "Здравей"
        assert memory.get("REF", "Hello", "Turkish", "model-a") == "Merhaba"
        migrated = json.loads(path.read_text(encoding="utf-8"))
        assert set(migrated["REF"]["translations"]) == {"Bulgarian", "Turkish"}


def test_unidentified_legacy_cache_cannot_cross_languages():
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "translations.json"
        path.write_text(
            json.dumps({"REF": {"source": "Hello", "translation": "Здравей"}}),
            encoding="utf-8",
        )
        memory = MemoryManager(path)

        assert memory.get("REF", "Hello", "Turkish", "model-a") is None


def test_run_translation_uses_cache_without_calling_translator(caplog):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        input_path = root / "input.xlsx"
        output_path = root / "output.xlsx"

        workbook = Workbook()
        worksheet = workbook.active
        worksheet["C1"] = "Reference"
        worksheet["D1"] = "Source"
        worksheet["E1"] = "Translation"
        worksheet["C2"] = "REF"
        worksheet["D2"] = "Hello {NAME}<br/>"
        workbook.save(input_path)

        memory = MemoryManager(root / "translations.json")
        memory.save(
            "REF",
            "Hello {NAME}<br/>",
            "Здравей {NAME}<br/>",
            "Bulgarian",
            MODEL,
        )

        def unexpected_call(items, language):
            raise AssertionError(
                f"unexpected translator call for {language}: {items!r}"
            )

        with caplog.at_level(logging.INFO):
            exit_code = run_translation(
                input_path,
                output_path,
                "Bulgarian",
                20,
                memory,
                batch_translator=unexpected_call,
            )

        result = load_workbook(output_path, read_only=True)
        assert exit_code == 0
        assert result.active["E2"].value == "Здравей {NAME}<br/>"
        assert "Need AI translation for 0 rows" in caplog.text
        result.close()


def test_run_translation_batches_api_results_and_persists_them():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        input_path = root / "input.xlsx"
        output_path = root / "output.xlsx"

        workbook = Workbook()
        worksheet = workbook.active
        worksheet["C1"] = "Reference"
        worksheet["D1"] = "Source"
        worksheet["E1"] = "Translation"
        worksheet["C2"] = "REF"
        worksheet["D2"] = "Hello {NAME}<br/>"
        workbook.save(input_path)

        memory = MemoryManager(root / "translations.json")
        calls = []

        def fake_translator(items, language):
            calls.append((items, language))
            return [{
                "index": items[0]["index"],
                "reference": items[0]["reference"],
                "translation": "Здравей {NAME}<br/>",
            }]

        exit_code = run_translation(
            input_path,
            output_path,
            "Bulgarian",
            20,
            memory,
            batch_translator=fake_translator,
        )

        result = load_workbook(output_path, read_only=True)
        assert exit_code == 0
        assert len(calls) == 1
        assert result.active["E2"].value == "Здравей {NAME}<br/>"
        assert memory.get(
            "REF",
            "Hello {NAME}<br/>",
            "Bulgarian",
            MODEL,
        ) == "Здравей {NAME}<br/>"
        result.close()


def test_cache_write_failure_keeps_translation_count_and_workbook(caplog):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        input_path = root / "input.xlsx"
        output_path = root / "output.xlsx"

        workbook = Workbook()
        worksheet = workbook.active
        worksheet["C1"] = "Reference"
        worksheet["D1"] = "Source"
        worksheet["C2"] = "REF"
        worksheet["D2"] = "Hello"
        workbook.save(input_path)

        memory = MemoryManager(root / "translations.json")

        def fail_cache_write(entries):
            raise OSError(f"disk unavailable for {len(entries)} entries")

        memory.save_many = fail_cache_write

        def fake_translator(items, language):
            assert language == "Bulgarian"
            return [{
                "index": items[0]["index"],
                "reference": items[0]["reference"],
                "translation": "Здравей",
            }]

        with caplog.at_level(logging.INFO):
            exit_code = run_translation(
                input_path,
                output_path,
                "Bulgarian",
                20,
                memory,
                batch_translator=fake_translator,
            )

        result = load_workbook(output_path, read_only=True)
        assert exit_code == 1
        assert result.active["E2"].value == "Здравей"
        assert "AI translations: 1" in caplog.text
        assert "Cache write failures: 1" in caplog.text
        assert "Incomplete translation" not in caplog.text
        assert "Translations were written to the workbook" in caplog.text
        result.close()
