import argparse
import json
import logging
import sys
from pathlib import Path

from openpyxl import load_workbook

from memory_manager import MemoryManager
from translator import MODEL, batch_translate, validate_translation

LOGGER = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent


def build_parser():
    parser = argparse.ArgumentParser(description="Translate an Excel survey workbook")
    parser.add_argument(
        "--input",
        type=Path,
        default=BASE_DIR / "input" / "English_Master.xlsx",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--target-language")
    parser.add_argument("--batch-size", type=int)
    return parser


def _project_path(path):
    return path if path.is_absolute() else BASE_DIR / path


def run_translation(
    input_file,
    output_file,
    target_language,
    batch_size,
    memory,
    batch_translator=None,
):
    if batch_size < 1:
        raise ValueError("batch size must be greater than zero")
    if Path(input_file).resolve() == Path(output_file).resolve():
        raise ValueError("input and output files must be different")

    batch_translator = batch_translator or batch_translate
    workbook = load_workbook(input_file)
    worksheet = workbook.active
    rows_to_translate = []
    cache_count = 0
    ai_count = 0
    failed_batches = 0
    failed_cache_writes = 0
    invalid_cache_removed = False

    for row in range(2, worksheet.max_row + 1):
        reference = worksheet[f"C{row}"].value
        source = worksheet[f"D{row}"].value
        if source is None or source == "":
            continue
        if not isinstance(source, str):
            raise ValueError(f"source text in row {row} must be a string")

        cached_translation = memory.get(reference, source, target_language, MODEL)
        if cached_translation is not None:
            valid, reason = validate_translation(source, cached_translation)
            if valid:
                worksheet[f"E{row}"] = cached_translation
                cache_count += 1
                LOGGER.info("Cache hit: %s", reference)
                continue

            LOGGER.warning("Invalid cache entry %s: %s", reference, reason)
            invalid_cache_removed |= memory.remove(
                reference, source, target_language, persist=False
            )

        rows_to_translate.append({
            "index": len(rows_to_translate),
            "row": row,
            "reference": reference,
            "text": source,
        })

    if invalid_cache_removed:
        memory.flush()

    LOGGER.info("Need AI translation for %d rows", len(rows_to_translate))

    for batch_start in range(0, len(rows_to_translate), batch_size):
        batch = rows_to_translate[batch_start:batch_start + batch_size]
        payload = [
            {
                "index": item["index"],
                "reference": item["reference"],
                "text": item["text"],
            }
            for item in batch
        ]
        LOGGER.info("Batch %d", batch_start // batch_size + 1)

        try:
            translations = batch_translator(payload, target_language)
        except Exception:
            LOGGER.exception("Batch %d failed", batch_start // batch_size + 1)
            failed_batches += 1
            continue

        lookup = {}
        for translated_item in translations:
            if not isinstance(translated_item, dict):
                LOGGER.warning("Invalid response item: %s", translated_item)
                continue
            reference = translated_item.get("reference")
            translation = translated_item.get("translation")
            index = translated_item.get("index")
            if not isinstance(translation, str) or not translation:
                LOGGER.warning("Invalid response item: %s", translated_item)
                continue
            if isinstance(index, int):
                lookup[index] = translation
            elif reference is not None:
                lookup[reference] = translation

        successful_entries = []
        translated_count = 0
        for item in batch:
            translated = lookup.get(item["index"])
            if translated is None:
                translated = lookup.get(item["reference"])
            if translated is None:
                continue

            valid, reason = validate_translation(item["text"], translated)
            if not valid:
                LOGGER.warning("Invalid translation %s: %s", item["reference"], reason)
                continue

            worksheet[f"E{item['row']}"] = translated
            successful_entries.append((
                item["reference"],
                item["text"],
                translated,
                target_language,
                MODEL,
            ))
            translated_count += 1

        ai_count += translated_count
        try:
            memory.save_many(successful_entries)
        except OSError:
            LOGGER.exception("Could not save translations to cache")
            failed_cache_writes += 1

    output_file.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output_file)

    LOGGER.info("========== SUMMARY ==========")
    LOGGER.info("Cache translations: %d", cache_count)
    LOGGER.info("AI translations: %d", ai_count)
    LOGGER.info("Cache write failures: %d", failed_cache_writes)
    LOGGER.info("Output file: %s", output_file)
    LOGGER.info("=============================")

    missing_count = len(rows_to_translate) - ai_count
    if failed_batches or missing_count:
        LOGGER.error(
            "Incomplete translation: %d failed batches, %d missing rows",
            failed_batches,
            missing_count,
        )
    if failed_cache_writes:
        LOGGER.error(
            "Translations were written to the workbook, but %d cache write(s) failed",
            failed_cache_writes,
        )
    return int(bool(failed_batches or missing_count or failed_cache_writes))


def main(argv=None):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    args = build_parser().parse_args(argv)

    with (BASE_DIR / "config.json").open("r", encoding="utf-8") as file:
        config = json.load(file)

    target_language = args.target_language or config["target_language"]
    batch_size = (
        args.batch_size
        if args.batch_size is not None
        else config["batch_size"]
    )
    input_file = _project_path(args.input)
    output_file = (
        _project_path(args.output)
        if args.output
        else BASE_DIR / "output" / f"{target_language}_Master.xlsx"
    )
    memory = MemoryManager(BASE_DIR / "memory" / "translations.json")

    return run_translation(
        input_file,
        output_file,
        target_language,
        batch_size,
        memory,
    )


if __name__ == "__main__":
    sys.exit(main())
