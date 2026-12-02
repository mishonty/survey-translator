# Survey Translator

A command-line tool that translates text in an Excel survey workbook with the
Google Gemini API. It preserves HTML tags, placeholders, and line breaks, and
caches validated translations to avoid repeat API calls.

## Requirements

- Python 3.10 or later
- A Google Gemini API key
- An Excel workbook with a reference in column C and source text in column D

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Set `GEMINI_API_KEY` in `.env`. Put the workbook at
`input/English_Master.xlsx`, or provide a path with `--input`.

## Run

```powershell
python translate_file.py
```

Options can override the input, output, target language, and batch size:

```powershell
python translate_file.py --input input/English_Master.xlsx --output output/Bulgarian_Master.xlsx --target-language Bulgarian --batch-size 20
```

Defaults, including the Gemini model and retry policy, are in `config.json`.
The generated workbook is written to `output/<language>_Master.xlsx` by
default. Valid cached translations are reused; newly translated entries are
written to the cache once per batch.

The script exits with status `1` if a batch fails, rows remain untranslated, or
a cache write fails. A cache-write failure is reported separately: validated
translations are still saved to the output workbook.

## Tests

```powershell
python -m pytest -q
```

## License

This project is distributed under the MIT License. See [LICENSE](LICENSE).

## Privacy

Source text that is not already cached is sent to the Google Gemini API for
translation. Do not send sensitive or confidential survey content unless you
are authorized to do so and the applicable data-handling requirements permit
it.

Input workbooks, generated workbooks, the translation cache, and `.env` are
excluded from Git because they may contain private survey content or secrets.
Do not publish real participant data, API keys, or translation-cache contents.
Use synthetic sample data if you want to include an example workbook in a
public portfolio.
