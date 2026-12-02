import json
import logging
import os
import re
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai

LOGGER = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

api_key = os.getenv("GEMINI_API_KEY")
if not api_key:
    LOGGER.warning("GEMINI_API_KEY is not set")

with (BASE_DIR / "config.json").open("r", encoding="utf-8") as f:
    config = json.load(f)

client = genai.Client(api_key=api_key) if api_key else None
MODEL = config["model"]
MAX_RETRIES = max(0, int(config.get("max_retries", 3)))
RETRY_INITIAL_DELAY = max(0.0, float(config.get("retry_initial_delay", 2)))

HTML_TAG_PATTERN = re.compile(r"<[^<>]+>")
PLACEHOLDER_PATTERN = re.compile(r"(?:\{[^{}\r\n]+\}|\{\{[^{}\r\n]+\}\})")
PROTECTED_TOKEN_PATTERN = re.compile(
    r"<[^<>]+>|\{\{[^{}\r\n]+\}\}|\{[^{}\r\n]+\}"
)

COMMON_RULES = """
You are a professional market research translator.
Rules:
- Preserve HTML tags exactly.
- Preserve every placeholder exactly.
- Preserve all line breaks.
- Do not explain or add prose.
""".strip()


def extract_protected_tokens(text):
    return PROTECTED_TOKEN_PATTERN.findall(text or "")


def validate_translation(source, translation):
    """Verify that protected structures survive translation."""
    if not isinstance(source, str):
        return False, "source is not text"
    if not isinstance(translation, str) or not translation.strip():
        return False, "translation is not text"

    source_tokens = extract_protected_tokens(source)
    translated_tokens = extract_protected_tokens(translation)

    source_html = HTML_TAG_PATTERN.findall(source or "")
    translated_html = HTML_TAG_PATTERN.findall(translation)
    if source_html != translated_html:
        return False, "HTML tags were changed or missing"
    source_placeholders = PLACEHOLDER_PATTERN.findall(source or "")
    translated_placeholders = PLACEHOLDER_PATTERN.findall(translation)
    if source_placeholders != translated_placeholders:
        return False, "placeholders were changed or missing"
    if source_tokens != translated_tokens:
        return False, "protected tokens were reordered"
    if (source or "").count("\n") != translation.count("\n"):
        return False, "line breaks were changed or missing"

    return True, None


def _is_retryable(error):
    status = getattr(error, "status_code", None)
    if status is not None:
        status = int(status) if str(status).isdigit() else status
        if status in {429, 500, 502, 503, 504}:
            return True
    message = str(error).lower()
    return any(token in message for token in (
        "rate limit", "quota", "temporarily", "timeout",
        "unavailable", "resource exhausted", "500", "502", "503", "504",
    ))


def generate_with_retries(prompt):
    if client is None:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to the project .env file."
        )

    last_error = None
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = client.models.generate_content(model=MODEL, contents=prompt)
            result = getattr(response, "text", None)
            if not result or not result.strip():
                raise RuntimeError("Gemini returned an empty response")
            return result.strip()
        except Exception as error:
            last_error = error
            if attempt >= MAX_RETRIES or not _is_retryable(error):
                raise RuntimeError(
                    f"Gemini request failed after {attempt + 1} attempt(s): {error}"
                ) from error

            delay = RETRY_INITIAL_DELAY * (2 ** attempt)
            LOGGER.warning(
                "Gemini request failed on attempt %d/%d; retrying in %.1fs: %s",
                attempt + 1, MAX_RETRIES + 1, delay, error,
            )
            time.sleep(delay)

    raise RuntimeError(f"Gemini request failed: {last_error}")


def translate(text, language="Bulgarian"):
    if not isinstance(text, str) or not text:
        raise ValueError("text must be a non-empty string")

    prompt = f"""{COMMON_RULES}

Translate to {language}.
Return only the translation.

TEXT:
{text}
"""

    for attempt in range(MAX_RETRIES + 1):
        result = generate_with_retries(prompt)
        valid, reason = validate_translation(text, result)
        if valid:
            return result

        if attempt >= MAX_RETRIES:
            raise RuntimeError(
                f"Translation failed preservation validation after {attempt + 1} "
                f"attempt(s): {reason}"
            )

        delay = RETRY_INITIAL_DELAY * (2 ** attempt)
        LOGGER.warning(
            "Preservation check failed on attempt %d/%d; retrying in %.1fs: %s",
            attempt + 1, MAX_RETRIES + 1, delay, reason,
        )
        time.sleep(delay)


def batch_translate(items, language="Bulgarian"):
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list")

    prompt = f"""{COMMON_RULES}

Translate all texts to {language}.
Return ONLY a valid JSON array. Do not wrap it in Markdown.

Input:
{json.dumps(items, ensure_ascii=False)}

Output format:
[
  {{"index":0,"reference":"REFERENCE","translation":"TRANSLATION"}}
]
"""

    for attempt in range(MAX_RETRIES + 1):
        try:
            result = generate_with_retries(prompt)
            if result.startswith("```"):
                lines = result.splitlines()
                if len(lines) >= 2:
                    result = "\n".join(lines[1:-1]).strip()

            parsed = json.loads(result)
            if not isinstance(parsed, list):
                raise ValueError("Gemini batch response must be a JSON array")

            source_by_reference = {
                item["reference"]: item["text"]
                for item in items
                if "reference" in item and "text" in item
            }
            source_by_index = {
                item["index"]: item["text"]
                for item in items
                if "index" in item and "text" in item
            }

            for translated_item in parsed:
                if not isinstance(translated_item, dict):
                    raise ValueError("batch response contains a non-object item")

                reference = translated_item.get("reference")
                translation = translated_item.get("translation")
                index = translated_item.get("index")
                source = source_by_index.get(index)
                if source is None:
                    source = source_by_reference.get(reference)
                if source is None:
                    continue

                valid, reason = validate_translation(source, translation)
                if not valid:
                    raise ValueError(
                        f"preservation validation failed for {reference}: {reason}"
                    )

            return parsed

        except (json.JSONDecodeError, ValueError) as error:
            if attempt >= MAX_RETRIES:
                raise RuntimeError(
                    f"Gemini returned invalid batch JSON after {attempt + 1} "
                    f"attempt(s): {error}"
                ) from error

            delay = RETRY_INITIAL_DELAY * (2 ** attempt)
            LOGGER.warning(
                "Invalid batch JSON on attempt %d/%d; retrying in %.1fs: %s",
                attempt + 1, MAX_RETRIES + 1, delay, error,
            )
            time.sleep(delay)
