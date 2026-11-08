# Aegis-Quant — Assistant Guidelines & Governance (`GEMINI.md`)

This document defines the core behavioral, linguistic, and development standards for AI coding assistants (Gemini / Antigravity) working on the **Aegis-Quant** algorithmic trading framework.

---

## 1. Language Policy & Artifact Governance

### Mandatory English for Technical & GitHub Artifacts
Everything pushed to GitHub or intended for developers, machine consumption, and repository maintenance **MUST be written in English**:
* **Source Code:** Function names, variable names, classes, interfaces, comments, docstrings, and type annotations.
* **Git Commits:** Conventional Commits specification in English (`feat: ...`, `fix: ...`, `chore: ...`, `refactor: ...`, `docs: ...`).
* **Changelog & Releases:** `CHANGELOG.md` entries, release notes, and GitHub Releases descriptions.
* **Git Tags:** Tag messages and annotations (e.g., `git tag -a v0.9.1 -m "Release description in English"`).
* **Pull Requests & Issues:** Titles, PR bodies, issue templates, review comments, and commit descriptions on GitHub.
* **CI/CD & Workflows:** GitHub Actions workflow names, step descriptions, and log messages (`.github/workflows/`).

### Permitted Spanish for End-User Facing Elements
The following user-facing elements remain in Spanish:
* **Direct Chat Interaction:** Communication with the user in the conversational prompt (unless English is requested).
* **End-User Web Dashboard UI:** Front-end labels, buttons, status indicators, and modal explanations intended for the trader/operator (`web_app/`).
* **Operator Alerts:** Signal Messenger / Telegram bot notifications dispatched to the operator's private channels.
* **Spanish Tax Engine Outputs:** Tax reports, audit tables, and AEAT-specific fiscal terms (Modelo 720, Renta WEB, IRPF).

---

## 2. Git Identity & Commit Attribution

All commits made in this repository must use the official GitHub profile credentials of **@LeDanix**:
* **Author Name:** `Daniel Saiz Azor`
* **Author Email:** `74117305+LeDanix@users.noreply.github.com`

Verify that all commits are attributed to this identity before committing:
```bash
git config user.name "Daniel Saiz Azor"
git config user.email "74117305+LeDanix@users.noreply.github.com"
```

---

## 3. Project Architecture & Standards

### Dependency Management (PEP 621)
* **Single Source of Truth:** `pyproject.toml` is the canonical configuration file for dependencies, tools, and build specifications.
* **No `requirements.txt`:** Do NOT create or maintain a `requirements.txt` file. Use `pip install -e .` or `pip install -e ".[dev]"`.
* **Lock & Sync:** Dependabot manages automated dependency version updates directly in `pyproject.toml`.

### Repository Hierarchy
* `aegis_quant/`: Core quantitative engine package (OOP architecture, dual-clock execution, risk manager, IBKR adapter).
* `scripts/`: Executable CLI tools (`scripts/main_backtest.py`, `scripts/daily_scanner.py`, `scripts/build_dashboard.py`, `scripts/audit_ai_daily.py`). Always use absolute root resolution (`BASE_DIR`).
* `iniciar_web.bat`: Standalone desktop launcher for Windows located at project root.
* `deploy/`: System deployment files (Docker containers, Systemd service templates, setup scripts).
* `docs/`: Technical documentation, roadmaps (`docs/ROADMAP.md`), and operational compliance guides.
* `web_app/`: Dynamic control dashboard served 24/7 on port 8085.
* `tests/`: Pytest automated test suite (must maintain 100% pass rate).

---

## 4. Quality Gates & Release Checklist

Before creating any commit, PR, or release tag:
1. **Pytest:** Run full suite (`pytest tests/`) — all tests must pass without failure.
2. **Ruff Linter & Formatter:** Run `ruff check .` and `ruff format --check .` — zero errors or warnings allowed.
3. **Anti-Secrets Guard:** Never commit `.env` files, live API tokens, or session credentials.
4. **Git Tagging:** Follow Semantic Versioning (`vMAJOR.MINOR.PATCH`) with annotated tags in English.

---

## 5. UI/UX Design Standards & Visual Guidelines

All graphical interfaces and front-end implementations (`web_app/`) must adhere to strict institutional financial software standards:

### Institutional & Minimalist Aesthetic
* The visual design must resemble professional financial terminals (Bloomberg, Reuters, Interactive Brokers TWS).
* Clean typography (`Inter`, tabular mono digits), subtle monochromatic borders (`border-slate-200 dark:border-slate-700`), and restrained brand accents (`brand-700 / #065f46`).

### Strict No-Emoji Policy in UI Controls
* **NEVER include emojis** in UI buttons, card headers, tabs, navigation bars, modal dialogs, or form field labels.
* Use clean typography, crisp CSS geometric indicators (e.g. status dots), or sober vector SVG icons where strictly necessary.

### Concise UI Copy & Zero In-UI Subtitles
* **DO NOT clutter input fields with verbose conversational explanations, educational subtitles, or multi-line helper paragraphs.**
* Form labels must be concise, direct, and functional (e.g., `Destinatario (Teléfono / UUID)`, `URL Pasarela`, `API Key`, `Bot Token`, `Chat ID`, `Topic Thread ID`).
* Status badges must be minimalist and functional (e.g., `Activo`, `Inactivo`).

### Strict Separation of Documentation
* **User interfaces are execution and monitoring dashboards, not user manuals.**
* All operational explanations, tutorials, architectural workflows, setup guides, and configuration instructions must be documented comprehensively in [`docs/MANUAL_DE_USO.md`](docs/MANUAL_DE_USO.md), keeping the dashboard interface clean, fast, and professional.
