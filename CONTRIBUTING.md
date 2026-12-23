# Contributing to Depot

Thank you for your interest in contributing to Depot!

## Development Prerequisites

- **Python** 3.11+ (tested with 3.12)
- **Node.js** 20+ (with npm)
- **Git**
- Optional: **7-Zip** (`7z`) for `.7z` / `.rar` / split archive manifest inspection

## Local Setup

```bash
# Backend
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

# Frontend
cd ../frontend
npm ci
```

Copy `.env.example` to `.env` in the repository root and customize values if needed. On Windows, you can run both servers together with `.\scripts\dev.ps1`.

## Running Checks

Before opening a pull request, verify both the frontend build and backend test suite pass:

```bash
# Frontend TypeScript check + production build
cd frontend
npm run build

# Backend test suite (uses isolated temporary fixtures; never touches real libraries)
cd ../backend
pytest tests -v
```

## Contribution Guidelines

- **Preserve the non-destructive read-only guarantee:** never introduce code that writes, renames, moves, extracts into, or deletes files inside configured source asset libraries.
- Keep pull requests focused and include tests for new backend behavior or bug fixes.
- Do not commit `.env`, `data/`, `backups/`, internal hostnames, private paths, or copyrighted assets.
- Keep frontend changes accessible (`aria-label` on icon-only controls, keyboard focus rings, WCAG AA contrast).
