"""First-party extension catalog and per-profile installation store.

Marketplace entries are built into this application. The registry never imports
or executes extension packages supplied by a browser or workspace.
"""

from __future__ import annotations

import json
import asyncio
import ipaddress
import os
import re
import socket
import shutil
import subprocess
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

import httpx

from backend.core.security import redact_secrets
from backend.services.advanced_extensions import run_read_only, vulnerability_scan


class ExtensionError(ValueError):
    pass


def _entry(
    extension_id: str,
    name: str,
    description: str,
    category: str,
    icon: str,
    capabilities: list[str],
    *,
    tags: tuple[str, ...] = (),
    configuration: dict[str, Any] | None = None,
    permissions: list[str] | None = None,
    dependencies: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": extension_id,
        "name": name,
        "description": description,
        "publisher": "Mantis",
        "version": "1.0.0",
        "category": category,
        "icon": icon,
        "tags": list(tags),
        "capabilities": capabilities,
        "configuration": configuration or {},
        "permissions": permissions or [],
        "dependencies": dependencies or [],
        "source": "builtin",
    }


EXTENSIONS: tuple[dict[str, Any], ...] = (
    _entry("python-support", "Python Support", "Python syntax, language selection, diagnostics and run support in the Mantis editor.", "Programming", "Code2", ["editor.language.python", "editor.run.python"], tags=("python", "language")),
    _entry("javascript-support", "JavaScript Support", "JavaScript syntax, language selection and run support in the Mantis editor.", "Programming", "Braces", ["editor.language.javascript", "editor.run.javascript"], tags=("javascript", "node", "language")),
    _entry("typescript-support", "TypeScript Support", "TypeScript and TSX syntax, language selection and Monaco diagnostics.", "Programming", "FileCode2", ["editor.language.typescript", "editor.language.tsx"], tags=("typescript", "tsx", "language")),
    _entry("react-support", "React Support", "JSX and TSX editing support through the existing Monaco language service.", "Programming", "Atom", ["editor.language.jsx", "editor.language.tsx"], tags=("react", "jsx", "tsx")),
    _entry("html-css-support", "HTML/CSS Support", "HTML, CSS and SCSS syntax and editor language modes.", "Programming", "PanelsTopLeft", ["editor.language.html", "editor.language.css", "editor.language.scss"], tags=("html", "css", "scss")),
    _entry("sql-support", "SQL Support", "SQL syntax highlighting and language selection in the editor.", "Programming", "Database", ["editor.language.sql"], tags=("sql", "database")),
    _entry("prettier", "Prettier", "Use Mantis editor formatting commands and format-on-save for supported open files.", "Productivity", "Sparkles", ["editor.format", "editor.format_on_save"], tags=("format", "formatter")),
    _entry("eslint", "ESLint", "Surface ESLint diagnostics when the workspace has an ESLint language server available.", "Productivity", "ShieldAlert", ["editor.diagnostics.eslint"], tags=("lint", "javascript", "typescript")),
    _entry("json-formatter", "JSON Formatter", "Validate and pretty-print JSON text without writing files automatically.", "Productivity", "Braces", ["text.format.json"], tags=("json", "format")),
    _entry("error-detector", "Error Detector", "Use editor diagnostics and Problems to inspect detected code issues.", "Productivity", "CircleAlert", ["editor.diagnostics", "problems"], tags=("errors", "diagnostics")),
    _entry("markdown-preview", "Markdown Preview", "Render Markdown through Mantis Markdown support and preview APIs.", "Productivity", "FileText", ["editor.preview.markdown"], tags=("markdown", "preview")),
    _entry("rest-api-tester", "REST API Tester", "Store named HTTP request templates for later execution from the Mantis workspace.", "Productivity", "Globe", ["http.request_templates"], tags=("http", "rest", "api"), configuration={"base_url": "", "timeout_seconds": 10}),
    _entry("repository-explorer", "Repository Explorer", "Browse repositories from the connected GitHub account in the GitHub panel.", "GitHub", "Github", ["github.repositories"], tags=("github", "repository")),
    _entry("branch-manager", "Branch Manager", "Inspect and manage local Git branches and GitHub branches.", "GitHub", "GitBranch", ["git.branches", "github.branches"], tags=("branch", "git")),
    _entry("commit-history", "Commit History", "Browse local Git history and connected GitHub commits.", "GitHub", "History", ["git.history", "github.commits"], tags=("commits", "git")),
    _entry("pull-request-manager", "Pull Request Manager", "Review and manage pull requests in the GitHub panel.", "GitHub", "GitPullRequest", ["github.pull_requests"], tags=("github", "reviews")),
    _entry("git-diff-viewer", "Git Diff Viewer", "Inspect staged, working-tree and commit diffs in Source Control.", "GitHub", "GitCompareArrows", ["git.diff"], tags=("git", "diff")),
    _entry("merge-conflict-resolver", "Merge Conflict Resolver", "Inspect and resolve Git conflict stages in Source Control.", "GitHub", "GitMerge", ["git.conflicts"], tags=("git", "merge")),
    _entry("ai-code-reviewer", "AI Code Reviewer", "Ask the configured AI model to review supplied code for correctness and maintainability.", "AI", "ScanEye", ["ai.review"], tags=("review", "code")),
    _entry("ai-bug-detector", "AI Bug Detector", "Ask the configured AI model to identify likely defects in supplied code.", "AI", "Bug", ["ai.bug_detection"], tags=("debug", "bugs")),
    _entry("ai-code-explainer", "AI Code Explainer", "Ask the configured AI model to explain supplied code.", "AI", "BookOpen", ["ai.explain"], tags=("explain", "code")),
    _entry("ai-test-generator", "AI Test Generator", "Ask the configured AI model to draft tests for supplied code.", "AI", "TestTube", ["ai.generate_tests"], tags=("tests", "code")),
    _entry("ai-code-optimizer", "AI Code Optimizer", "Ask the configured AI model for a focused optimization proposal.", "AI", "Gauge", ["ai.optimize"], tags=("performance", "code")),
    _entry("ai-documentation-generator", "AI Documentation Generator", "Ask the configured AI model to draft documentation for supplied code.", "AI", "FileCode", ["ai.document"], tags=("documentation", "code")),
    _entry("ai-security-scanner", "AI Security Scanner", "Ask the configured AI model to review supplied code for security risks.", "AI", "ShieldCheck", ["ai.security_review"], tags=("security", "code")),
    _entry("postgresql-explorer", "PostgreSQL Explorer", "Configure a PostgreSQL connection profile. A database driver is required to query it.", "Database and DevOps", "Database", ["database.postgresql"], tags=("postgresql", "database"), configuration={"host": "", "port": 5432, "database": "", "username": "", "ssl": True}),
    _entry("mongodb-explorer", "MongoDB Explorer", "Configure a MongoDB connection profile. A database driver is required to query it.", "Database and DevOps", "Database", ["database.mongodb"], tags=("mongodb", "database"), configuration={"uri": "", "database": ""}),
    _entry("docker-manager", "Docker Manager", "Inspect Docker availability and local containers when Docker CLI is installed.", "Database and DevOps", "Container", ["devops.docker"], tags=("docker", "containers")),
    _entry("api-monitor", "API Monitor", "Keep named HTTP endpoint profiles with the REST API tester configuration.", "Database and DevOps", "Activity", ["http.monitor_profiles"], tags=("api", "monitor"), configuration={"base_url": "", "interval_seconds": 60}),
    _entry("deployment-assistant", "Deployment Assistant", "Ask the configured AI model for deployment guidance based on supplied project context.", "Database and DevOps", "Rocket", ["ai.deployment_advice"], tags=("deployment", "devops")),
    _entry("jupyter-notebook-support", "Jupyter Notebook Support", "Inspect notebook cells and stored outputs without executing notebook code.", "Advanced Development", "NotebookPen", ["notebook.inspect"], tags=("jupyter", "notebook", "python"), permissions=["Read notebook files in the active workspace"]),
    _entry("code-coverage-analyzer", "Code Coverage Analyzer", "Read coverage.xml reports and identify uncovered source lines.", "Advanced Development", "ChartNoAxesCombined", ["coverage.read_report"], tags=("coverage", "tests"), permissions=["Read coverage.xml in the active workspace"]),
    _entry("performance-profiler", "Performance Profiler", "Provide a bounded AI analysis of supplied code and explain how to profile it safely.", "Advanced Development", "Gauge", ["performance.analyze_code"], tags=("profile", "performance")),
    _entry("dependency-manager", "Dependency Manager", "Inventory Python and npm dependencies from project manifests without changing packages.", "Advanced Development", "PackageSearch", ["dependencies.inventory"], tags=("packages", "dependencies"), permissions=["Read dependency manifests"]),
    _entry("advanced-code-search", "Advanced Code Search", "Search project text or locate Python functions and classes with file and line references.", "Advanced Development", "SearchCode", ["workspace.search", "workspace.symbols"], tags=("search", "symbols"), permissions=["Read non-sensitive workspace text files"]),
    _entry("secrets-detector", "Secrets Detector", "Scan non-sensitive project text files for likely exposed credentials and report masked findings only.", "Security", "KeyRound", ["security.scan_secrets"], tags=("secrets", "credentials"), permissions=["Read non-sensitive workspace text files"]),
    _entry("license-compliance-checker", "License Compliance Checker", "Inventory dependency licenses from local package metadata and flag unknown licenses for review.", "Security", "Scale", ["security.licenses"], tags=("license", "compliance"), permissions=["Read package manifests and local package metadata"]),
    _entry("dependency-vulnerability-checker", "Dependency Vulnerability Checker", "Run pip-audit against requirements.txt after confirmation; no package is installed or changed.", "Security", "ShieldCheck", ["security.dependencies"], tags=("vulnerability", "dependencies"), dependencies=["pip-audit (optional external scanner)"]),
    _entry("code-quality-dashboard", "Code Quality Dashboard", "Summarize source size, Python complexity estimates, TODO markers and repeated lines.", "Security", "Gauge", ["quality.metrics"], tags=("complexity", "duplication"), permissions=["Read non-sensitive workspace text files"]),
    _entry("permission-auditor", "Permission Auditor", "Inspect package scripts and GitHub workflow permissions for risky patterns.", "Security", "ShieldAlert", ["security.permissions"], tags=("permissions", "audit"), permissions=["Read package.json and GitHub workflow files"]),
    _entry("task-runner", "Task Runner", "Inspect the existing Mantis task list; commands still run through the existing terminal approval flow.", "Automation and DevOps", "ListTodo", ["tasks.inspect"], tags=("tasks", "commands"), permissions=["Read .mantis/tasks.json and package scripts"]),
    _entry("cicd-pipeline-manager", "CI/CD Pipeline Manager", "Inspect local GitHub Actions workflow files and validate their YAML structure.", "Automation and DevOps", "Workflow", ["github.actions.workflows"], tags=("ci", "cd", "actions"), permissions=["Read .github/workflows"]),
    _entry("github-actions-builder", "GitHub Actions Builder", "Validate workflow YAML supplied for review without writing files or running workflows.", "Automation and DevOps", "Workflow", ["github.actions.validate"], tags=("github", "yaml")),
    _entry("environment-manager", "Environment Manager", "List environment variable names from example templates without reading local secret values.", "Automation and DevOps", "SlidersHorizontal", ["environment.inspect"], tags=("environment", "configuration"), permissions=["Read example environment templates; never read .env values"]),
    _entry("log-viewer", "Log Viewer", "Read bounded workspace .log files, filter by level and redact likely secrets.", "Automation and DevOps", "ScrollText", ["logs.read"], tags=("logs", "debug"), permissions=["Read workspace .log files"]),
    _entry("ssh-remote-explorer", "SSH / Remote Explorer", "Remote SSH sessions are unavailable until a secure isolated SSH runtime is configured.", "Automation and DevOps", "Cable", ["remote.ssh"], tags=("ssh", "remote"), configuration={"host": "", "port": 22, "username": ""}, permissions=["SSH credentials and remote filesystem access (not enabled)"]),
    _entry("multi-agent-orchestrator", "Multi-Agent Orchestrator", "Describe an orchestration plan using configured Mantis agent metadata; no subagents are launched.", "Advanced AI Agent", "Network", ["agents.plan"], tags=("agents", "orchestration")),
    _entry("visual-workflow-builder", "Visual Workflow Builder", "Validate workflow step definitions stored in extension settings; workflow execution is not enabled.", "Advanced AI Agent", "Workflow", ["workflows.validate"], tags=("workflow", "automation"), configuration={"steps": []}),
    _entry("mcp-server-connector", "MCP Server Connector", "Store local MCP server connection metadata; remote MCP connections and tool execution are disabled.", "Advanced AI Agent", "PlugZap", ["mcp.configuration"], tags=("mcp", "tools"), configuration={"servers": []}, permissions=["External tool access (not enabled)"]),
    _entry("project-memory", "Project Memory", "Save and retrieve project notes in this profile's workspace-scoped extension settings.", "Advanced AI Agent", "Brain", ["memory.read", "memory.write"], tags=("memory", "context"), configuration={"notes": []}, permissions=["Read and write this profile's extension settings"]),
    _entry("human-approval-manager", "Human Approval Manager", "Record local approval decisions in extension run history; it does not replace operation-specific approvals.", "Advanced AI Agent", "BadgeCheck", ["approval.audit"], tags=("approval", "audit")),
    _entry("live-collaboration", "Live Collaboration", "Live multi-user editing requires authenticated accounts and a shared synchronization service, which are not configured.", "Collaboration", "UsersRound", ["collaboration.presence"], tags=("collaboration", "presence")),
    _entry("code-review-comments", "Code Review Comments", "Review code through the existing GitHub pull request review panel; standalone line comments require a repository review session.", "Collaboration", "MessageSquareCode", ["github.review_comments"], tags=("comments", "review")),
    _entry("project-activity-feed", "Project Activity Feed", "View extension operations and their timestamps through the existing extension activity log.", "Collaboration", "Activity", ["activity.extensions"], tags=("activity", "history")),
    _entry("team-task-board", "Team Task Board", "Inspect workspace TODO tasks through the existing Mantis task discovery service.", "Collaboration", "Kanban", ["tasks.todos"], tags=("tasks", "team")),
    _entry("shared-terminal-sessions", "Shared Terminal Sessions", "Shared terminals require authenticated team membership and are not enabled; local terminal sessions remain private.", "Collaboration", "SquareTerminal", ["terminal.shared"], tags=("terminal", "collaboration"), permissions=["Shared process access (not enabled)"]),
)

_BY_ID = {item["id"]: item for item in EXTENSIONS}
_CATALOG_ORDER = {item["id"]: index for index, item in enumerate(EXTENSIONS)}
_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{1,79}$")
_PROFILE_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,100}$")


class ExtensionService:
    def __init__(self, db_path: str | Path | None = None):
        if db_path is None:
            root = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Mantis"
            db_path = root / "extensions.sqlite3"
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            probe = self.db_path.parent / ".extensions-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError:
            self.db_path = Path(tempfile.gettempdir()) / "Mantis" / "extensions.sqlite3"
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connection() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS extension_installations (
                    profile_id TEXT NOT NULL,
                    extension_id TEXT NOT NULL,
                    scope TEXT NOT NULL CHECK(scope IN ('user','workspace')),
                    workspace_path TEXT NOT NULL DEFAULT '',
                    version TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    configuration_json TEXT NOT NULL DEFAULT '{}',
                    installed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(profile_id, extension_id, scope, workspace_path)
                );
                CREATE TABLE IF NOT EXISTS extension_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_id TEXT NOT NULL,
                    extension_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    workspace_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS extension_events_profile ON extension_events(profile_id, created_at);
                CREATE TABLE IF NOT EXISTS extension_logs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_id TEXT NOT NULL,
                    extension_id TEXT NOT NULL,
                    workspace_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK(status IN ('success','error')),
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS extension_logs_profile ON extension_logs(profile_id, extension_id, created_at);
            """)

    @staticmethod
    def validate_profile(profile_id: str | None) -> str:
        candidate = (profile_id or "local-default").strip()
        if not _PROFILE_PATTERN.fullmatch(candidate):
            raise ExtensionError("Invalid local profile identifier")
        return candidate

    @staticmethod
    def normalize_scope(scope: str, workspace_path: str | None) -> tuple[str, str]:
        if scope not in {"user", "workspace"}:
            raise ExtensionError("Scope must be user or workspace")
        if scope == "workspace":
            if not workspace_path or len(workspace_path) > 4000:
                raise ExtensionError("A workspace path is required for workspace-scoped extensions")
            path = str(Path(workspace_path).expanduser().resolve())
            return scope, path.casefold() if os.name == "nt" else path
        return scope, ""

    def _write_event(self, connection: sqlite3.Connection, profile: str, extension_id: str, action: str, scope: str, workspace_path: str) -> None:
        connection.execute("INSERT INTO extension_events(profile_id, extension_id, action, scope, workspace_path) VALUES (?, ?, ?, ?, ?)", (profile, extension_id, action, scope, workspace_path))

    def _rows(self, profile: str, scope: str, workspace_path: str) -> dict[tuple[str, str, str], sqlite3.Row]:
        with self._lock, self._connection() as connection:
            rows = connection.execute("SELECT * FROM extension_installations WHERE profile_id=? AND (scope='user' OR (scope='workspace' AND workspace_path=?))", (profile, workspace_path)).fetchall()
        return {(row["extension_id"], row["scope"], row["workspace_path"]): row for row in rows}

    def catalog(self, profile_id: str | None, scope: str = "user", workspace_path: str | None = None, *, query: str = "", category: str = "all", sort: str = "popular") -> list[dict[str, Any]]:
        profile = self.validate_profile(profile_id)
        scope, path = self.normalize_scope(scope, workspace_path)
        installed = self._rows(profile, scope, path)
        values: list[dict[str, Any]] = []
        normalized = query.casefold().strip()
        for source in EXTENSIONS:
            item = dict(source)
            if category not in {"all", item["category"]}:
                continue
            haystack = " ".join((item["name"], item["description"], item["publisher"], item["category"], *item["tags"], *item["capabilities"])).casefold()
            if normalized and normalized not in haystack:
                continue
            workspace_record = installed.get((item["id"], "workspace", path))
            user_record = installed.get((item["id"], "user", ""))
            record = workspace_record or user_record
            item["inherited"] = scope == "workspace" and workspace_record is None and user_record is not None
            item["installed"] = record is not None
            item["enabled"] = bool(record["enabled"]) if record else False
            item["installed_version"] = record["version"] if record else None
            item["scope"] = record["scope"] if record else None
            item["configuration_values"] = json.loads(record["configuration_json"]) if record else {}
            item["has_update"] = bool(record and record["version"] != item["version"])
            values.append(item)
        if sort == "name":
            values.sort(key=lambda item: item["name"].casefold())
        elif sort == "category":
            values.sort(key=lambda item: (item["category"], item["name"].casefold()))
        else:
            values.sort(key=lambda item: (not item["installed"], _CATALOG_ORDER[item["id"]]))
        return values

    def details(self, profile_id: str | None, extension_id: str, scope: str = "user", workspace_path: str | None = None) -> dict[str, Any]:
        item = next((value for value in self.catalog(profile_id, scope, workspace_path) if value["id"] == extension_id), None)
        if item is None:
            raise ExtensionError("Extension was not found")
        return item

    def installed(self, profile_id: str | None, scope: str = "user", workspace_path: str | None = None) -> list[dict[str, Any]]:
        return [item for item in self.catalog(profile_id, scope, workspace_path) if item["installed"]]

    def install(self, profile_id: str | None, extension_id: str, scope: str = "user", workspace_path: str | None = None) -> dict[str, Any]:
        profile = self.validate_profile(profile_id)
        scope, path = self.normalize_scope(scope, workspace_path)
        definition = _BY_ID.get(extension_id)
        if definition is None:
            raise ExtensionError("Extension is not in the trusted built-in registry")
        with self._lock, self._connection() as connection:
            connection.execute("INSERT OR IGNORE INTO extension_installations(profile_id, extension_id, scope, workspace_path, version, enabled, configuration_json) VALUES (?, ?, ?, ?, ?, 1, ?)", (profile, extension_id, scope, path, definition["version"], json.dumps(definition["configuration"], separators=(",", ":"))))
            self._write_event(connection, profile, extension_id, "install", scope, path)
        return self.details(profile, extension_id, scope, workspace_path)

    def uninstall(self, profile_id: str | None, extension_id: str, scope: str = "user", workspace_path: str | None = None) -> None:
        profile = self.validate_profile(profile_id)
        scope, path = self.normalize_scope(scope, workspace_path)
        if extension_id not in _BY_ID:
            raise ExtensionError("Extension was not found")
        with self._lock, self._connection() as connection:
            connection.execute("DELETE FROM extension_installations WHERE profile_id=? AND extension_id=? AND scope=? AND workspace_path=?", (profile, extension_id, scope, path))
            self._write_event(connection, profile, extension_id, "uninstall", scope, path)

    def set_enabled(self, profile_id: str | None, extension_id: str, enabled: bool, scope: str = "user", workspace_path: str | None = None) -> dict[str, Any]:
        profile = self.validate_profile(profile_id)
        scope, path = self.normalize_scope(scope, workspace_path)
        if extension_id not in _BY_ID:
            raise ExtensionError("Extension was not found")
        with self._lock, self._connection() as connection:
            result = connection.execute("UPDATE extension_installations SET enabled=?, updated_at=CURRENT_TIMESTAMP WHERE profile_id=? AND extension_id=? AND scope=? AND workspace_path=?", (int(enabled), profile, extension_id, scope, path))
            if not result.rowcount:
                raise ExtensionError("Install this extension before changing its enabled state")
            self._write_event(connection, profile, extension_id, "enable" if enabled else "disable", scope, path)
        return self.details(profile, extension_id, scope, workspace_path)

    def update(self, profile_id: str | None, extension_id: str, scope: str = "user", workspace_path: str | None = None) -> dict[str, Any]:
        profile = self.validate_profile(profile_id)
        scope, path = self.normalize_scope(scope, workspace_path)
        definition = _BY_ID.get(extension_id)
        if definition is None:
            raise ExtensionError("Extension was not found")
        with self._lock, self._connection() as connection:
            result = connection.execute("UPDATE extension_installations SET version=?, updated_at=CURRENT_TIMESTAMP WHERE profile_id=? AND extension_id=? AND scope=? AND workspace_path=?", (definition["version"], profile, extension_id, scope, path))
            if not result.rowcount:
                raise ExtensionError("Install this extension before updating it")
            self._write_event(connection, profile, extension_id, "update", scope, path)
        return self.details(profile, extension_id, scope, workspace_path)

    def configure(self, profile_id: str | None, extension_id: str, values: dict[str, Any], scope: str = "user", workspace_path: str | None = None) -> dict[str, Any]:
        profile = self.validate_profile(profile_id)
        scope, path = self.normalize_scope(scope, workspace_path)
        definition = _BY_ID.get(extension_id)
        if definition is None:
            raise ExtensionError("Extension was not found")
        allowed = definition["configuration"]
        if set(values) - set(allowed):
            raise ExtensionError("Configuration contains unsupported settings")
        merged = {**allowed, **values}
        encoded = json.dumps(merged, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 20_000:
            raise ExtensionError("Configuration is too large")
        if redact_secrets(encoded) != encoded or re.search(r"mongodb(?:\+srv)?://[^/@:]+:[^/@]+@", encoded, re.IGNORECASE):
            raise ExtensionError("Credential-bearing settings are not stored until encrypted secret storage is configured")
        with self._lock, self._connection() as connection:
            result = connection.execute("UPDATE extension_installations SET configuration_json=?, updated_at=CURRENT_TIMESTAMP WHERE profile_id=? AND extension_id=? AND scope=? AND workspace_path=?", (encoded, profile, extension_id, scope, path))
            if not result.rowcount:
                raise ExtensionError("Install this extension before configuring it")
            self._write_event(connection, profile, extension_id, "configure", scope, path)
        return self.details(profile, extension_id, scope, workspace_path)

    def agent_tools(self, profile_id: str | None, workspace_path: str | None = None) -> list[dict[str, Any]]:
        installed = self.installed(profile_id, "workspace" if workspace_path else "user", workspace_path)
        return [
            {"id": item["id"], "name": item["name"], "capabilities": item["capabilities"], "description": item["description"]}
            for item in installed if item["enabled"]
        ]

    def logs(self, profile_id: str | None, extension_id: str, workspace_path: str | None = None) -> list[dict[str, Any]]:
        profile = self.validate_profile(profile_id)
        if extension_id not in _BY_ID:
            raise ExtensionError("Extension was not found")
        _, path = self.normalize_scope("workspace", workspace_path) if workspace_path else ("user", "")
        with self._lock, self._connection() as connection:
            rows = connection.execute("SELECT status, message, created_at FROM extension_logs WHERE profile_id=? AND extension_id=? AND workspace_path=? ORDER BY run_id DESC LIMIT 30", (profile, extension_id, path)).fetchall()
        return [dict(row) for row in rows]

    def _log_run(self, profile: str, extension_id: str, workspace_path: str | None, status: str, message: str) -> None:
        path = self.normalize_scope("workspace", workspace_path)[1] if workspace_path else ""
        safe_message = redact_secrets(message)[:500]
        with self._lock, self._connection() as connection:
            connection.execute("INSERT INTO extension_logs(profile_id, extension_id, workspace_path, status, message) VALUES (?, ?, ?, ?, ?)", (profile, extension_id, path, status, safe_message))

    async def execute(self, profile_id: str | None, extension_id: str, values: dict[str, Any], *, gateway: Any | None = None, workspace_path: str | None = None) -> dict[str, Any]:
        profile = self.validate_profile(profile_id)
        try:
            result = await self._execute_enabled_capability(profile, extension_id, values, gateway=gateway, workspace_path=workspace_path)
        except Exception as exc:
            self._log_run(profile, extension_id, workspace_path, "error", str(exc))
            raise
        message = f"Approval decision recorded: {result['decision']}" if isinstance(result, dict) and result.get("decision") in {"approve", "reject", "cancel"} else "Extension action completed"
        self._log_run(profile, extension_id, workspace_path, "success", message)
        return result

    async def _execute_enabled_capability(self, profile_id: str, extension_id: str, values: dict[str, Any], *, gateway: Any | None = None, workspace_path: str | None = None) -> dict[str, Any]:
        """Run an enabled, host-owned capability. No extension-supplied code is loaded."""
        profile = self.validate_profile(profile_id)
        installed = self.details(profile, extension_id, "workspace" if workspace_path else "user", workspace_path)
        if not installed["installed"] or not installed["enabled"]:
            raise ExtensionError(f"{installed['name']} must be installed and enabled first")
        if not isinstance(values, dict) or len(json.dumps(values, ensure_ascii=False)) > 100_000:
            raise ExtensionError("Extension input must be an object under 100 KB")

        if extension_id == "json-formatter":
            content = values.get("content")
            if not isinstance(content, str) or len(content) > 2_000_000:
                raise ExtensionError("Provide JSON text under 2 MB")
            try:
                formatted = json.dumps(json.loads(content), ensure_ascii=False, indent=2) + "\n"
            except (json.JSONDecodeError, RecursionError) as exc:
                raise ExtensionError(f"Invalid JSON: {exc}") from None
            return {"result": formatted, "operation": "format_json"}

        ai_prompts = {
            "ai-code-reviewer": "Review this code for correctness, maintainability, and concrete risks. Return concise findings with severity and file/line references when present.",
            "ai-bug-detector": "Find likely bugs in this code. Explain each issue and suggest a minimal fix. Do not invent runtime results.",
            "ai-code-explainer": "Explain this code, its inputs, outputs, and important control flow in clear language.",
            "ai-test-generator": "Draft focused tests for this code. State framework assumptions and avoid claiming they were executed.",
            "ai-code-optimizer": "Suggest measurable, behavior-preserving optimizations for this code. Explain tradeoffs; do not rewrite unrelated code.",
            "ai-documentation-generator": "Draft useful documentation for this code, including purpose, usage, and relevant edge cases.",
            "ai-security-scanner": "Review this code for security vulnerabilities. Report concrete evidence, impact, and remediation. Do not claim a full audit.",
            "deployment-assistant": "Give deployment guidance for the supplied project context. Identify assumptions and ask for missing platform details instead of guessing.",
            "performance-profiler": "Analyze this supplied code for likely performance and memory bottlenecks. Do not claim you executed or profiled it; recommend a concrete profiling command and explain what evidence to collect.",
            "multi-agent-orchestrator": "Break this project task into frontend, backend, database, and testing workstreams. Return an ordered plan and dependencies only; do not claim other agents were launched.",
        }
        if extension_id in ai_prompts:
            if gateway is None:
                raise ExtensionError("The AI model gateway is unavailable")
            content = values.get("content") or values.get("task")
            if not isinstance(content, str) or not content.strip() or len(content) > 80_000:
                raise ExtensionError("Provide code or task context under 80 KB")
            response = await gateway.complete([
                {"role": "system", "content": ai_prompts[extension_id]},
                {"role": "user", "content": redact_secrets(content)},
            ], profile="general", allow_fallback=False)
            return {"result": response.content or "", "model": response.model_used}

        workspace_tools = {
            "jupyter-notebook-support", "code-coverage-analyzer", "dependency-manager",
            "advanced-code-search", "secrets-detector", "license-compliance-checker",
            "dependency-vulnerability-checker", "code-quality-dashboard", "permission-auditor",
            "task-runner", "cicd-pipeline-manager", "github-actions-builder",
            "environment-manager", "log-viewer",
        }
        if extension_id in workspace_tools:
            if not workspace_path:
                raise ExtensionError("Open a workspace before running this project extension")
            try:
                return run_read_only(extension_id, Path(workspace_path), values)
            except (OSError, ValueError) as exc:
                raise ExtensionError(str(exc)[:500]) from None

        if extension_id == "dependency-vulnerability-checker":
            if not workspace_path:
                raise ExtensionError("Open a workspace before running this project extension")
            try:
                result = await asyncio.to_thread(vulnerability_scan, Path(workspace_path), confirmed=values.get("confirmed") is True)
                return result
            except (OSError, ValueError) as exc:
                raise ExtensionError(str(exc)[:500]) from None

        if extension_id == "project-memory":
            note = values.get("note")
            if not isinstance(note, str) or not note.strip() or len(note) > 2_000:
                raise ExtensionError("Provide a project note under 2 KB")
            effective = self.details(profile, extension_id, "workspace" if workspace_path else "user", workspace_path)
            target_scope = effective.get("scope") or "user"
            config_path = workspace_path if target_scope == "workspace" else None
            config = effective.get("configuration_values", {})
            notes = config.get("notes", [])
            if not isinstance(notes, list):
                notes = []
            notes = [*notes[-49:], redact_secrets(note.strip())]
            saved = self.configure(profile, extension_id, {"notes": notes}, target_scope, config_path)
            return {"result": f"Saved project memory note. {len(notes)} note(s) are stored for this profile and scope.", "notes": saved["configuration_values"]["notes"]}

        if extension_id == "visual-workflow-builder":
            steps = values.get("steps")
            if not isinstance(steps, list) or len(steps) > 50:
                raise ExtensionError("Provide a workflow with at most 50 steps")
            allowed = {"manual", "run_extension", "condition", "review"}
            for step in steps:
                if not isinstance(step, dict) or step.get("type") not in allowed:
                    raise ExtensionError("Workflow steps must use manual, run_extension, condition, or review types")
            return {"valid": True, "step_count": len(steps), "execution": "Validation only; workflow execution is not enabled."}

        if extension_id == "human-approval-manager":
            decision = values.get("decision")
            if decision not in {"approve", "reject", "cancel"}:
                raise ExtensionError("Choose approve, reject, or cancel")
            summary = str(values.get("summary", ""))[:300]
            return {"decision": decision, "summary": redact_secrets(summary), "recorded_at": "Recorded in the extension run log"}

        if extension_id == "project-activity-feed":
            return {"events": self.logs(profile, "project-activity-feed", workspace_path), "message": "Shows this profile's extension run activity only."}

        if extension_id == "rest-api-tester":
            url = values.get("url")
            if not isinstance(url, str) or len(url) > 2_000:
                raise ExtensionError("Provide a valid public HTTP or HTTPS URL")
            parts = urlsplit(url)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
                raise ExtensionError("Only public HTTP and HTTPS URLs without embedded credentials are allowed")
            try:
                addresses = {item[4][0] for item in socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)}
            except OSError as exc:
                raise ExtensionError(f"Could not resolve API host: {exc}") from None
            if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
                raise ExtensionError("Requests to local or private network addresses are blocked")
            method = str(values.get("method", "GET")).upper()
            if method not in {"GET", "HEAD"}:
                raise ExtensionError("Only GET and HEAD requests are supported")
            try:
                async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                    response = await client.request(method, url)
            except httpx.HTTPError as exc:
                raise ExtensionError(f"HTTP request failed: {type(exc).__name__}") from None
            return {"status": response.status_code, "headers": {key: value for key, value in response.headers.items() if key.lower() in {"content-type", "content-length", "cache-control"}}, "body": response.text[:20_000], "truncated": len(response.content) > 20_000}

        if extension_id == "docker-manager":
            docker = shutil.which("docker")
            if not docker:
                raise ExtensionError("Docker CLI is not installed or not available on PATH")
            try:
                result = await asyncio.to_thread(subprocess.run, [docker, "ps", "--format", "{{json .}}"], capture_output=True, text=True, timeout=8, check=False)
            except subprocess.TimeoutExpired:
                raise ExtensionError("Docker did not respond within 8 seconds") from None
            if result.returncode:
                raise ExtensionError((result.stderr or "Docker command failed")[:1000])
            containers = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            return {"containers": containers}

        raise ExtensionError(f"{installed['name']} is integrated through its Mantis editor or source-control view; it has no standalone run action")

