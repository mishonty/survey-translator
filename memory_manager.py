import json
import logging
import os
import tempfile
import time

LOGGER = logging.getLogger(__name__)


class MemoryManager:

    def __init__(self, file_path=None, legacy_language="Bulgarian"):

        if file_path is None:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            file_path = os.path.join(base_dir, "memory", "translations.json")

        self.file_path = os.path.abspath(file_path)
        self.legacy_language = legacy_language

        os.makedirs(os.path.dirname(self.file_path) or ".", exist_ok=True)

        self.memory = {}

        if not os.path.exists(self.file_path):
            self._write_memory()
            return

        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)

            if not isinstance(loaded, dict):
                raise ValueError("cache root must be a JSON object")

            self.memory = self._migrate(loaded)

        except (json.JSONDecodeError, ValueError, OSError) as error:
            backup_path = f"{self.file_path}.corrupt"

            if os.path.exists(self.file_path):
                if os.path.exists(backup_path):
                    os.remove(backup_path)
                os.replace(self.file_path, backup_path)

            LOGGER.error("Cache was invalid and moved to %s: %s", backup_path, error)
            self._write_memory()

    def _migrate(self, loaded):
        migrated = {}
        changed = False

        for key, item in loaded.items():
            if not isinstance(item, dict):
                continue

            source = item.get("source")
            if not isinstance(source, str):
                continue

            translations = item.get("translations")
            if isinstance(translations, dict):
                migrated[str(key)] = {
                    "source": source,
                    "translations": {
                        str(language): text
                        for language, text in translations.items()
                        if isinstance(text, str)
                    },
                    "models": item.get("models", {})
                    if isinstance(item.get("models"), dict)
                    else {},
                }
                continue

            reference = str(key)
            translation = item.get("translation")

            # Composite entries created by the previous implementation.
            if "|" in reference and isinstance(item.get("language"), str):
                reference = reference.split("|", 1)[0]
                language = item["language"]
            else:
                language = self.legacy_language

            if not isinstance(translation, str):
                continue

            changed = True
            entry = migrated.setdefault(reference, {
                "source": source,
                "translations": {},
                "models": {},
            })
            if entry["source"] == source:
                entry["translations"][language] = translation
                if isinstance(item.get("model"), str):
                    entry["models"][language] = item["model"]

        if changed:
            LOGGER.info("Cache migrated to reference/language format")
            self._write_memory(migrated)
        return migrated

    def _write_memory(self, memory=None):
        directory = os.path.dirname(self.file_path) or "."
        os.makedirs(directory, exist_ok=True)
        temporary_path = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=directory,
                prefix=".translations.",
                suffix=".tmp",
                delete=False,
            ) as f:
                temporary_path = f.name
                json.dump(
                    memory if memory is not None else self.memory,
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
                f.flush()
                os.fsync(f.fileno())

            for attempt in range(4):
                try:
                    os.replace(temporary_path, self.file_path)
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    delay = 0.1 * (2 ** attempt)
                    LOGGER.warning(
                        "Cache file is temporarily locked; retrying in %.1fs",
                        delay,
                    )
                    time.sleep(delay)

        except OSError:
            if temporary_path and os.path.exists(temporary_path):
                os.remove(temporary_path)
            raise

    def get(self, reference, source, language=None, model=None):
        if reference is None:
            return None

        item = self.memory.get(str(reference))
        if not item or item["source"] != source:
            return None

        translation = item["translations"].get(language)
        if not isinstance(translation, str):
            return None

        cached_model = item.get("models", {}).get(language)
        if cached_model and model and cached_model != model:
            return None

        return translation

    def remove(self, reference, source=None, language=None, persist=True):
        if reference is None:
            return False

        item = self.memory.get(str(reference))
        if item and (source is None or item["source"] == source):
            if language:
                item["translations"].pop(language, None)
                item.setdefault("models", {}).pop(language, None)
                if not item["translations"]:
                    self.memory.pop(str(reference), None)
            else:
                self.memory.pop(str(reference), None)
            if persist:
                self.flush()
            return True
        return False

    def save(self, reference, source, translation, language=None, model=None):
        self.save_many([(reference, source, translation, language, model)])

    def save_many(self, entries):
        entries = [entry for entry in entries if entry[0] is not None]
        for reference, source, translation, language, model in entries:
            if not isinstance(source, str) or not isinstance(translation, str):
                raise ValueError("cache source and translation must be text")
            if not isinstance(language, str) or not language:
                raise ValueError("cache language is required")

        for reference, source, translation, language, model in entries:
            item = self.memory.get(str(reference))
            if item and item["source"] != source:
                item = None

            if item is None:
                item = {"source": source, "translations": {}, "models": {}}

            item["translations"][language] = translation
            if model:
                item["models"][language] = model

            self.memory[str(reference)] = item

        if entries:
            self.flush()

    def flush(self):
        self._write_memory()