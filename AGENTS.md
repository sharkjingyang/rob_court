# Repository Guidelines

## Project Structure

- `direct_jinze.py` prepares a session and submits a reservation through HTTP and retries only explicit pre-opening rejections.
- `multi_direct_jinze.py` runs the original multi-person schedule through independent HTTP processes.
- `booking_template.json` contains the captured, redacted form request template.
- `booking_config.local.json` contains local reservation defaults and candidate information; it is ignored by Git.
- `tests/` contains isolated tests using mocked network calls.
- `court_logs/` and `court_receipts/` are runtime artifacts, not source files.

## Development and Testing

Use Python 3 and install `requests` with `python3 -m pip install requests`. Run `python3 direct_jinze.py --help` and `python3 -m unittest discover -s tests`. The scripts default to real reservations starting at 08:59:59; add `--check` for an offline check, and only run in submit mode when that behavior is intended.

Follow PEP 8, preserve UTF-8 text, and keep changes focused. New isolated logic should have tests under `tests/`; mock HTTP requests to avoid real submissions. Verify actual field or selector changes against safe scenarios and describe changes in booking behavior.

## Security

Do not add credentials or personal data to tracked files. Use environment variables or an ignored local configuration file. Booking receipts and request files may contain sensitive tokens; do not share them. Never automatically retry a request whose result is uncertain.
