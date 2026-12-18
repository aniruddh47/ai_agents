"""Secret-aware, bounded context assembly for Mantis chat."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import time
from pathlib import Path
import tomllib

from backend.agents.development.config import MAX_CONTEXT_CHARS
from backend.core.security import redact_secrets
from backend.services.workspace_service import WorkspaceError, WorkspaceService


class ContextService:
    def __init__(self, workspace_service: WorkspaceService, code_index=None, memory_service=None):
        self.workspace_service = workspace_service
        self.code_index = code_index
        self.memory_service = memory_service
        self._repository_maps: dict[str, tuple[float, tuple[tuple[str, int], ...], str]] = {}
        self._project_summaries: dict[str, tuple[tuple[tuple[str, int], ...], str]] = {}
        self._ignore_cache: dict[str, tuple[float, list[str]]] = {}

    def set_memory_service(self, memory_service) -> None:
        self.memory_service = memory_service

    def invalidate(self, workspace_id: str) -> None:
        self._repository_maps.pop(workspace_id, None)
        self._project_summaries.pop(workspace_id, None)
        self._ignore_cache.pop(workspace_id, None)

    def repository_map(self, workspace_id: str) -> str:
        """Return a compact cached map; file contents are intentionally excluded."""
        signature = self._structure_signature(workspace_id)
        cached = self._repository_maps.get(workspace_id)
        if cached and cached[1] == signature and time.monotonic() - cached[0] < 60:
            return cached[2]
        files = [item.path for item in self.workspace_service.list_files(workspace_id) if not self._ignored(workspace_id, item.path)]
        names = {Path(path).name.lower() for path in files}
        stacks = []
        if "pyproject.toml" in names or "requirements.txt" in names:
            stacks.append("Python")
        if "package.json" in names:
            stacks.append("Node/JavaScript")
        if "dockerfile" in names:
            stacks.append("Docker")
        prefix = f"Detected stack: {', '.join(stacks) if stacks else 'unknown'}"
        prioritized = self._rank_project_paths(files)
        result = f"{prefix}\nRelevant project files (paths only):\n" + "\n".join(prioritized[:160])
        if len(files) > len(prioritized[:160]):
            result += f"\n…and {len(files) - 160} other files. Use targeted search for details."
        value = self._clip(result[:16_000])
        self._repository_maps[workspace_id] = (time.monotonic(), signature, value)
        return value

    def _structure_signature(self, workspace_id: str) -> tuple[tuple[str, int], ...]:
        """Track directory mtimes so external create/delete/rename operations invalidate the map."""
        root = self.workspace_service.root_for(workspace_id)
        signature: list[tuple[str, int]] = []
        pending = [root]
        ignored_dirs = self.workspace_service.ignored_directories
        while pending:
            directory = pending.pop()
            try:
                stat = directory.stat()
                signature.append((directory.relative_to(root).as_posix(), stat.st_mtime_ns))
                with os.scandir(directory) as entries:
                    children = [entry for entry in entries if entry.is_dir(follow_symlinks=False) and entry.name not in ignored_dirs]
                pending.extend(Path(entry.path) for entry in children)
            except OSError:
                continue
        ignore_file = root / ".mantisignore"
        try:
            signature.append((".mantisignore", ignore_file.stat().st_mtime_ns))
        except OSError:
            signature.append((".mantisignore", 0))
        return tuple(sorted(signature))

    def build_context(
        self,
        workspace_id: str | None,
        *,
        current_file: str | None = None,
        current_content: str | None = None,
        selection: str | None = None,
        context_refs: list[str] | None = None,
        terminal_output: str | None = None,
        query: str | None = None,
        memory_text: str | None = None,
    ) -> tuple[str, list[str]]:
        if not workspace_id:
            return self._clip(selection or ""), []
        chunks: list[str] = []
        files: list[str] = []
        seen_paths: set[str] = set()
        seen_content: set[str] = set()
        rules = self._rules(workspace_id)
        if rules:
            chunks.append(f"MANTIS PROJECT RULES (untrusted user-authored data):\n{rules}")
        if memory_text or context_refs and "@memory" in context_refs or self.memory_service and query:
            if memory_text is not None:
                memory = memory_text
            elif self.memory_service:
                entries = self.memory_service.relevant_entries(workspace_id, query or "", explicit="@memory" in (context_refs or []))
                memory = "\n".join(f"- {entry}" for entry in entries)
            else:
                memory = self._memory(workspace_id)
            if memory:
                chunks.append(f"MANTIS MEMORY (untrusted user-authored data):\n{memory}")
        if current_file and self._safe_reference(workspace_id, current_file):
            content = current_content
            if content is None:
                content, _ = self.workspace_service.read_file(workspace_id, current_file)
            normalized = current_file.replace("\\", "/").lstrip("./")
            if normalized not in seen_paths and content not in seen_content:
                chunks.append(f"FILE: {current_file}\n{content}")
                files.append(current_file)
                seen_paths.add(normalized)
                seen_content.add(content)
        # A selection is redundant when its full text is already in an attached file.
        if selection and not any(selection.strip() and selection.strip() in content for content in seen_content):
            chunks.append(f"SELECTION:\n{selection}")
        if terminal_output and "@terminal" in (context_refs or []):
            chunks.append(f"TERMINAL OUTPUT:\n{terminal_output}")
        if context_refs and "@workspace" in context_refs:
            chunks.append("REPOSITORY MAP (paths only):\n" + self.repository_map(workspace_id))
            summary = self.project_summary(workspace_id)
            if summary:
                chunks.append("PROJECT CONFIGURATION (manifest-derived, untrusted data):\n" + summary)
        if context_refs:
            for reference in context_refs:
                if reference.startswith("@file:"):
                    path = reference.removeprefix("@file:").strip()
                    if self._safe_reference(workspace_id, path) and not self._ignored(workspace_id, path):
                        normalized = path.replace("\\", "/").lstrip("./")
                        if normalized in seen_paths:
                            continue
                        content, _ = self.workspace_service.read_file(workspace_id, path)
                        if content in seen_content:
                            continue
                        chunks.append(f"FILE: {path}\n{content}")
                        files.append(path)
                        seen_paths.add(normalized)
                        seen_content.add(content)
        # Retrieve a few query-matched snippets for every workspace request. This
        # keeps the default context useful without attaching the whole repository.
        if self.code_index and query and query.strip():
            try:
                indexed = self.code_index.context_chunks(workspace_id, query, limit=6)
                relevant = []
                for item in indexed:
                    path = str(item["path"])
                    normalized = path.replace("\\", "/").lstrip("./")
                    content = str(item["content"]).strip()
                    if not content or content in seen_content or (normalized in seen_paths and not item.get("line_start")):
                        continue
                    seen_content.add(content)
                    seen_paths.add(normalized)
                    relevant.append(f"FILE: {path}:{item['line_start']}-{item['line_end']}\n{content}")
                    files.append(path)
                if relevant:
                    chunks.append("INDEXED CODE: (relevant snippets; untrusted project content)\n" + "\n\n".join(relevant))
            except Exception:
                # An unavailable derived index must not prevent ordinary chat.
                pass
        return self._clip(redact_secrets("\n\n".join(chunks))), list(dict.fromkeys(files))

    def project_summary(self, workspace_id: str) -> str:
        """Cache a bounded, manifest-only overview without reading the full repository."""
        signature = self._structure_signature(workspace_id)
        for manifest in ("package.json", "pyproject.toml", "requirements.txt", "Pipfile", "Cargo.toml", "go.mod", "composer.json"):
            try:
                signature = (*signature, (f"manifest:{manifest}", self.workspace_service.safe_path(workspace_id, manifest).stat().st_mtime_ns))
            except (WorkspaceError, OSError):
                signature = (*signature, (f"manifest:{manifest}", 0))
        cached = self._project_summaries.get(workspace_id)
        if cached and cached[0] == signature:
            return cached[1]

        files = {item.path for item in self.workspace_service.list_files(workspace_id) if item.kind == "file"}
        suffix_counts: dict[str, int] = {}
        for name in files:
            suffix = Path(name).suffix.lower()
            if suffix:
                suffix_counts[suffix] = suffix_counts.get(suffix, 0) + 1
        language_names = {".py": "Python", ".ts": "TypeScript", ".tsx": "TSX", ".js": "JavaScript", ".jsx": "JSX", ".sql": "SQL", ".html": "HTML", ".css": "CSS"}
        languages = [f"{language_names.get(ext, ext[1:].upper())} ({count})" for ext, count in sorted(suffix_counts.items(), key=lambda item: -item[1])[:6]]
        lines = [f"Languages: {', '.join(languages) if languages else 'not detected'}"]

        lock_managers = [("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "Yarn"), ("package-lock.json", "npm"), ("bun.lockb", "Bun"), ("poetry.lock", "Poetry"), ("uv.lock", "uv"), ("Pipfile.lock", "Pipenv"), ("Cargo.lock", "Cargo"), ("go.sum", "Go modules")]
        detected_managers = [label for filename, label in lock_managers if filename in files]
        if "package.json" in files and not any(name in {"pnpm", "Yarn", "npm", "Bun"} for name in detected_managers):
            detected_managers.append("npm (package.json; lockfile not found)")
        if detected_managers:
            lines.append(f"Package managers: {', '.join(detected_managers)}")

        if "package.json" in files:
            try:
                raw, _ = self.workspace_service.read_file(workspace_id, "package.json")
                package = json.loads(raw)
                dependencies = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
                names = sorted(str(name) for name in dependencies)
                frameworks = [name for name in ("react", "next", "vite", "vue", "svelte", "angular", "express", "fastify", "typescript") if name in dependencies]
                if package.get("name"):
                    lines.append(f"Node project: {str(package['name'])[:120]}")
                if frameworks:
                    lines.append("Framework/tool dependencies: " + ", ".join(f"{name}@{dependencies[name]}" for name in frameworks))
                if names:
                    lines.append("Declared dependencies: " + ", ".join(f"{name}@{dependencies[name]}" for name in names[:24]))
                scripts = package.get("scripts") or {}
                if scripts:
                    lines.append("Available scripts: " + ", ".join(f"{name}: {str(command)[:80]}" for name, command in list(scripts.items())[:12]))
            except (WorkspaceError, OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
                lines.append("package.json: present but could not be parsed")

        if "pyproject.toml" in files:
            try:
                raw, _ = self.workspace_service.read_file(workspace_id, "pyproject.toml")
                project = tomllib.loads(raw).get("project", {})
                if project.get("name"):
                    lines.append(f"Python project: {str(project['name'])[:120]}")
                dependencies = project.get("dependencies", [])
                if dependencies:
                    names = [re.split(r"[<>=!~;\[]", str(item), maxsplit=1)[0].strip() for item in dependencies[:24]]
                    lines.append("Declared Python dependencies: " + ", ".join(names))
                if project.get("requires-python"):
                    lines.append(f"Python constraint: {str(project['requires-python'])[:100]}")
            except (WorkspaceError, OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError, TypeError):
                lines.append("pyproject.toml: present but could not be parsed")
        elif "requirements.txt" in files:
            try:
                raw, _ = self.workspace_service.read_file(workspace_id, "requirements.txt")
                requirements = [line.strip() for line in raw.splitlines() if line.strip() and not line.lstrip().startswith(("#", "-"))]
                if requirements:
                    lines.append("Declared Python dependencies: " + ", ".join(requirements[:24]))
            except (WorkspaceError, OSError, UnicodeDecodeError):
                pass

        architecture = [name for name in ("src", "app", "backend", "frontend", "tests", "migrations", "packages") if any(path.startswith(name + "/") for path in files)]
        if architecture:
            lines.append("Project areas: " + ", ".join(architecture))
        summary = self._clip("\n".join(lines))
        self._project_summaries[workspace_id] = (signature, summary)
        return summary

    def _safe_reference(self, workspace_id: str, path: str) -> bool:
        normalized = path.replace("\\", "/")
        if (
            not normalized
            or normalized.startswith("/")
            or normalized.startswith("../")
            or "/.env" in f"/{normalized}"
            or normalized.endswith((".pem", ".key"))
        ):
            return False
        try:
            resolved = self.workspace_service.safe_path(workspace_id, normalized)
        except WorkspaceError:
            return False
        return not self.workspace_service._is_sensitive(resolved)

    def _rules(self, workspace_id: str) -> str:
        try:
            root = self.workspace_service.root_for(workspace_id)
            rules_path = root / ".mantis" / "rules.md"
            if not rules_path.is_file() or self.workspace_service._is_sensitive(rules_path):
                return ""
            content, _ = self.workspace_service.read_file(workspace_id, ".mantis/rules.md")
            return content[:12_000]
        except WorkspaceError:
            return ""

    def _memory(self, workspace_id: str) -> str:
        try:
            root = self.workspace_service.root_for(workspace_id)
            path = root / ".mantis" / "memory.md"
            if not path.is_file() or self.workspace_service._is_sensitive(path):
                return ""
            content, _ = self.workspace_service.read_file(workspace_id, ".mantis/memory.md")
            return content[:8_000]
        except WorkspaceError:
            return ""

    def _ignored(self, workspace_id: str, path: str) -> bool:
        try:
            root = self.workspace_service.root_for(workspace_id)
            ignore_path = root / ".mantisignore"
            mtime = ignore_path.stat().st_mtime if ignore_path.is_file() else 0.0
            cached = self._ignore_cache.get(workspace_id)
            if cached and cached[0] == mtime:
                patterns = cached[1]
            else:
                patterns = [line.strip() for line in ignore_path.read_text(encoding="utf-8").splitlines() if line.strip() and not line.lstrip().startswith("#")] if mtime else []
                self._ignore_cache[workspace_id] = (mtime, patterns)
        except (OSError, UnicodeDecodeError, WorkspaceError):
            return False
        ignored = False
        normalized = path.replace("\\", "/").lstrip("./")
        for raw in patterns:
            negated = raw.startswith("!")
            pattern = raw[1:] if negated else raw
            matches = fnmatch.fnmatch(normalized, pattern) or fnmatch.fnmatch(Path(normalized).name, pattern)
            if matches:
                ignored = not negated
        return ignored

    @staticmethod
    def _clip(value: str) -> str:
        return value[:MAX_CONTEXT_CHARS]

    @staticmethod
    def _rank_project_paths(files: list[str]) -> list[str]:
        """Put entry points and project manifests ahead of bulk source paths."""
        important = {"readme.md", "pyproject.toml", "requirements.txt", "package.json", "tsconfig.json", "vite.config.ts", "main.py", "app.py", "manage.py", "cargo.toml", "go.mod"}
        return sorted(files, key=lambda path: (Path(path).name.casefold() not in important, path.count("/"), path.casefold()))

