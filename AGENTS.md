# Repository Guidelines

## Project Structure & Module Organization

This repository contains a small Windows-oriented Selenium automation tool.

- `jinze_rob.py` drives one Chrome session, fills the Jinshuju reservation form, submits it, and saves a result screenshot.
- `multi_jinze.py` randomly assigns six candidates to configured court/time pairs and launches one `jinze_rob.py` process per assignment.
- `court_pic/` contains generated screenshots. Treat these as runtime artifacts, not source files.
- `.claude/settings.local.json` is local agent configuration and should not contain application logic.

Keep reusable browser or selection logic in functions in `jinze_rob.py`. If the project grows, move shared code into a package instead of duplicating it between entry-point scripts.

## Build, Test, and Development Commands

There is no build step or dependency manifest. Use Python 3 on Windows with Chrome installed:

```powershell
python -m pip install selenium
python jinze_rob.py --help
python jinze_rob.py --usr "Test User" --phone "00000000000" --court 3 --date 3 --time 1
python multi_jinze.py
```

The single-run command opens Chrome and may submit a real reservation. `multi_jinze.py` also deletes existing files in `court_pic/` and opens six command windows; run it only when that behavior is intended.

## Coding Style & Naming Conventions

Follow PEP 8: four-space indentation, `snake_case` for functions and variables, and `UPPER_SNAKE_CASE` for constants such as `COURTS`. Keep Selenium selectors close to the behavior they support and use explicit argument names. No formatter or linter is configured; avoid unrelated formatting changes. Preserve UTF-8 encoding, especially for Chinese labels and console messages.

## Testing Guidelines

No automated tests or coverage target currently exists. Before submitting changes, run `python jinze_rob.py --help` and exercise changed logic against a safe test scenario. New isolated logic should be covered with `pytest` tests under `tests/`, named `test_<behavior>.py`; mock browser interactions to avoid real submissions.

## Commit & Pull Request Guidelines

Git history is unavailable in this directory, so no existing commit convention can be inferred. Use short, imperative commits, for example `fix: detect disabled time slots`. Pull requests should describe the changed booking behavior, list verification performed, and call out selector or form-field changes. Attach screenshots only when useful, and redact names, phone numbers, and reservation details.

## Security & Configuration

Candidate names and phone numbers are currently embedded in the scripts. Do not add new credentials or personal data; prefer environment variables or an ignored local configuration file. Review generated screenshots before sharing them.
