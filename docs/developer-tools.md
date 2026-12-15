# Mantis Developer Tools

Open the wrench icon in the activity bar to use Test Explorer, Dependency Graph, Live Preview, API Playground, Database Console, and Debugger. Code Navigation is available from the Monaco editor context/actions and keyboard shortcuts.

## Runtime requirements

- Python tests run with the active Mantis Python environment and `pytest`.
- JavaScript tests require a workspace-local Vitest or Jest installation.
- Live Preview requires Node.js, the project package manager, installed project dependencies, and a `dev` or `start` script. The server binds to loopback and is stopped from the Preview panel.
- PostgreSQL connections require `pip install -r requirements-postgresql.txt`. Connection passwords stay in backend memory for the current backend session and are cleared on disconnect or backend restart.
- Python DAP debugging requires `pip install -r requirements-debugger.txt` in the Mantis Python environment. The adapter launches Python files inside the selected workspace only.
- Language-aware navigation requires a configured language server on the backend PATH (for example `pyright-langserver`/`pylsp` or `typescript-language-server`). Mantis reports when the adapter is unavailable.

## Safety and current limits

- API Playground blocks loopback and private network destinations, does not follow redirects, caps request and response sizes, and asks for confirmation for mutating HTTP methods. It currently sends JSON/raw text and headers; it does not persist collections, environments, credentials, or OpenAPI documents.
- Database Console currently supports PostgreSQL. Connections are scoped to a workspace and held in backend memory. Queries have a 15 second database timeout and return at most 500 rows. Read-only connections use PostgreSQL read-only transactions; writes require explicit confirmation.
- Test discovery uses test-file naming and source parsing. Results come from the real pytest/Vitest/Jest process. Test Explorer does not yet retain run history or parse every runner's individual case status format.
- Dependency Graph extracts Python AST imports and relative JavaScript/TypeScript imports. Large graphs are bounded; refresh the panel to re-analyze after edits. Third-party package resolution and all language grammars are not inferred.
- Debugger currently supports Python through debugpy/DAP. Breakpoint lines, continue, stepping, call stack, locals, and output are wired to DAP. Conditional breakpoints, watch expressions, and other language adapters are not included.
- Live Preview detects common package scripts and exposes the app through a loopback iframe. Project start scripts execute as the local user when Start Preview is clicked.
- Code Navigation uses the existing LSP bridge for definitions, declarations, implementations, references, and workspace symbols where the installed language server supports them. Document symbols continue to use Monaco's existing outline command.
