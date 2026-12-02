# Contributing to LocalFlix

Thank you for your interest in contributing to LocalFlix!

## Development Setup

```powershell
git clone <repo-url>
cd localflix
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## Guidelines

1. **Keep it lightweight:** Core streaming must continue to work without FFmpeg, a database, Node/React build steps, or internet access at runtime.
2. **Security first:** Never expose absolute host paths in viewer APIs, never log session tokens, and never execute shell commands with `shell=True`.
3. **Code style & checks:** Run Ruff and pytest before opening a PR:
   ```powershell
   .\.venv\Scripts\python.exe -m ruff check app tests run.py scripts
   .\.venv\Scripts\python.exe -m pytest -v
   ```
4. **Documentation:** Update `README.md`, `SECURITY.md`, or `TESTING.md` if your change alters user-facing behavior or security assumptions.
5. **Small focused commits:** Follow conventional commit prefixes (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).
