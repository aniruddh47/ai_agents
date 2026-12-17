# Complete Folder Structure

The tree below is the project-owned structure included in the audit. Contents of generated/third-party directories are intentionally omitted and listed separately.

```text
D:\ai_agents
├── .github/workflows/ci.yml
├── .mantis/launch.json, tasks.json
├── .vscode/settings.json
├── backend/
│   ├── agents/ (development, sample_agent, 11 planned-agent scaffolds)
│   ├── api/development.py
│   ├── core/ (config, registry, base agent, security, logger, schemas, exceptions)
│   ├── providers/ (base, Groq, mock, adapters, gateway, errors)
│   ├── services/ (workspace, context, editor, Git, terminal, execution, conversations, tasks, runs)
│   ├── tools/repository.py
│   ├── workflows/__init__.py
│   ├── main.py
│   └── worker.py
├── benchmarks/ (matrix, results, README)
├── configs/ (agents.yaml, models.yaml, providers.yaml)
├── docs/ (framework and Mantis documentation)
├── frontend/mantis/
│   ├── electron/ (main.ts, preload.ts)
│   ├── e2e/ (Playwright specs and server wrapper)
│   ├── scripts/ (color check, Electron launch)
│   ├── src/ (React app, Zustand store, services, components, themes, utilities, tests)
│   ├── package.json, package-lock.json, Vite/Tailwind/TypeScript configs
│   └── index.html, README.md
├── scripts/ (start/stop launcher and benchmark runner)
├── tests/ (unit, integration, evals)
├── .env, .env.example, .gitignore, pytest.ini, requirements.txt
├── README.md, CONTRIBUTING.md, FEATURE_AUDIT.md
├── MANTIS_IMPLEMENTATION_REPORT.md
└── start-mantis.bat
```

## Project-owned hidden/configuration items

`.env` exists and is sensitive; only its existence was recorded. `.env.example` documents names without a key. `.gitignore`, `.mantis`, `.vscode`, `.github`, `pytest.ini`, YAML configuration and package lockfiles are project-owned configuration. No existing VS Code extension manifest (`package.json` with `contributes`/`engines.vscode`) was found.

## Excluded directories

| Directory | Purpose | Audit treatment |
|---|---|---|
| `node_modules` | Installed JavaScript dependencies | Counted as third-party, contents excluded |
| `.venv`, `.venv-py311`, `.python312` | Python runtimes/dependencies | Contents excluded |
| `.git` | Git object/database | Metadata inspected through safe status/branch query; contents excluded |
| `__pycache__`, `.pytest_cache`, `coverage` | Generated Python/test caches | Contents excluded |
| `dist`, `build`, `.vite`, `dist-electron` | Build output | Contents excluded |
| `playwright-report`, `test-results` | Generated test artifacts | Contents excluded |

The `src/company_platform` tree contains only generated Python bytecode under the exclusion rule; no project-owned source file was available there for analysis.
