"""Safe, read-only project analyzers for the advanced extension catalog."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import subprocess
import tomllib
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from backend.core.security import redact_secrets


IGNORED = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", ".next", "coverage", ".mypy_cache"}
SENSITIVE_NAMES = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"}
TEXT_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md", ".txt", ".sh", ".bat", ".ps1", ".sql", ".html", ".css", ".xml", ".log"}
SECRET_PATTERNS = (
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("credential assignment", re.compile(r"(?i)\b(api[_-]?key|secret|password|token|access[_-]?key)\b\s*[:=]\s*[\"']?[^\s\"',;]{8,}")),
    ("provider token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16})\b")),
)


def _files(root: Path, *, suffixes: set[str] | None = None, limit: int = 5000):
    count = 0
    for path in root.rglob("*"):
        count += 1
        if count > limit * 10:
            break
        try:
            relative = path.relative_to(root)
            if path.is_symlink() or any(part.lower() in IGNORED for part in relative.parts):
                continue
            if any(part.lower() in SENSITIVE_NAMES or part.lower().startswith(".env.") for part in relative.parts):
                continue
            if not path.is_file() or (suffixes is not None and path.suffix.lower() not in suffixes):
                continue
            if path.stat().st_size > 1_000_000:
                continue
            if count > limit:
                break
            yield path, relative.as_posix()
        except OSError:
            continue


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _regular_file(root: Path, path: Path) -> bool:
    try:
        relative = path.relative_to(root)
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                return False
        path.resolve(strict=True).relative_to(root.resolve())
        return path.is_file()
    except (OSError, ValueError):
        return False


def advanced_search(root: Path, query: str = "", *, symbols: bool = False, regex: bool = False) -> dict[str, Any]:
    if not query.strip() and not symbols:
        raise ValueError("Enter a search term or enable symbol search")
    # Treat input as literal text even when a future client submits regex=true;
    # user-controlled regular expressions can stall scans with catastrophic backtracking.
    pattern = re.compile(re.escape(query), re.IGNORECASE) if query else re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+\w+")
    matches = []
    for path, relative in _files(root, suffixes=TEXT_SUFFIXES):
        text = _read(path)
        if text is None:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                matches.append({"path": relative, "line": line_number, "text": redact_secrets(line.strip())[:400]})
                if len(matches) >= 500:
                    return {"matches": matches, "truncated": True}
    return {"matches": matches, "truncated": False}


def scan_secrets(root: Path) -> dict[str, Any]:
    findings = []
    for path, relative in _files(root, suffixes=TEXT_SUFFIXES):
        text = _read(path)
        if text is None:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            for kind, pattern in SECRET_PATTERNS:
                if pattern.search(line):
                    findings.append({"path": relative, "line": line_number, "kind": kind, "value": "[redacted]"})
                    break
            if len(findings) >= 500:
                return {"findings": findings, "truncated": True}
    return {"findings": findings, "truncated": False}


def quality_report(root: Path) -> dict[str, Any]:
    total_lines = 0
    files = 0
    todos = []
    functions = []
    exact_lines: Counter[str] = Counter()
    duplicate_blocks: dict[str, dict[str, Any]] = {}
    for path, relative in _files(root, suffixes=TEXT_SUFFIXES):
        text = _read(path)
        if text is None:
            continue
        files += 1
        lines = text.splitlines()
        total_lines += len(lines)
        exact_lines.update(line.strip() for line in lines if len(line.strip()) >= 40)
        if path.suffix.lower() in {".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs", ".sql"}:
            code_lines = [(number, re.sub(r"\s+", " ", line.strip())) for number, line in enumerate(lines, 1)
                          if line.strip() and not line.lstrip().startswith(("#", "//", "*", "--"))]
            for offset in range(max(0, len(code_lines) - 4)):
                window = code_lines[offset:offset + 5]
                if any(len(line) < 4 for _, line in window):
                    continue
                signature = hashlib.sha256("\n".join(line for _, line in window).encode("utf-8")).hexdigest()
                block = duplicate_blocks.get(signature)
                if block is None:
                    if len(duplicate_blocks) >= 50_000:
                        break
                    block = duplicate_blocks.setdefault(signature, {"locations": [], "snippet": "\n".join(line for _, line in window)[:500]})
                location = {"path": relative, "start_line": window[0][0], "end_line": window[-1][0]}
                if location not in block["locations"] and len(block["locations"]) < 10:
                    block["locations"].append(location)
        for number, line in enumerate(lines, start=1):
            if re.search(r"\b(TODO|FIXME|XXX)\b", line, re.IGNORECASE):
                todos.append({"path": relative, "line": number, "text": redact_secrets(line.strip())[:250]})
        if path.suffix.lower() == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    complexity = 1 + sum(isinstance(item, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.ExceptHandler, ast.IfExp, ast.BoolOp, ast.Match)) for item in ast.walk(node))
                    functions.append({"name": node.name, "path": relative, "line": node.lineno, "complexity_estimate": complexity})
    duplicates = [{"count": count, "line": line[:250]} for line, count in exact_lines.most_common(100) if count > 1]
    repeated_blocks = [{"similarity": "exact normalized five-line block", "snippet": redact_secrets(item["snippet"]), "locations": item["locations"]}
                       for item in duplicate_blocks.values() if len(item["locations"]) > 1]
    repeated_blocks.sort(key=lambda item: -len(item["locations"]))
    return {"files_scanned": files, "lines_scanned": total_lines, "todo_findings": todos[:500], "python_functions": sorted(functions, key=lambda item: item["complexity_estimate"], reverse=True)[:100], "repeated_lines": duplicates, "duplicate_blocks": repeated_blocks[:100], "duplicate_scan_truncated": len(duplicate_blocks) >= 50_000}


def dependency_inventory(root: Path) -> dict[str, Any]:
    packages: list[dict[str, Any]] = []
    manifest = root / "package.json"
    if _regular_file(root, manifest):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            for group in ("dependencies", "devDependencies", "optionalDependencies"):
                for name, version in data.get(group, {}).items():
                    packages.append({"name": name, "version": version, "manager": "npm", "group": group})
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
    for manifest in (root / "requirements.txt", root / "requirements-dev.txt"):
        if _regular_file(root, manifest):
            text = _read(manifest) or ""
            for raw in text.splitlines():
                line = raw.strip()
                if line and not line.startswith(("#", "-")):
                    match = re.match(r"([A-Za-z0-9_.-]+)\s*(.*)", line)
                    if match:
                        packages.append({"name": match.group(1), "version": match.group(2) or "unspecified", "manager": "pip", "group": manifest.name})
    pyproject = root / "pyproject.toml"
    if _regular_file(root, pyproject):
        try:
            document = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            for group, items in (("project", document.get("project", {}).get("dependencies", [])), ("optional", [item for values in document.get("project", {}).get("optional-dependencies", {}).values() for item in values])):
                for item in items:
                    match = re.match(r"([A-Za-z0-9_.-]+)\s*(.*)", item)
                    if match:
                        packages.append({"name": match.group(1), "version": match.group(2) or "unspecified", "manager": "pip", "group": group})
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError):
            pass
    return {"packages": packages, "count": len(packages), "updates": "Version freshness requires a configured package registry; no packages were changed."}


def license_report(root: Path) -> dict[str, Any]:
    inventory = dependency_inventory(root)["packages"]
    results = []
    for package in inventory:
        license_name = "Unknown"
        review = True
        if package["manager"] == "npm":
            if not re.fullmatch(r"(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_.-]+", package["name"]):
                results.append({**package, "license": "Unknown", "review_recommended": True})
                continue
            metadata = root / "node_modules" / package["name"] / "package.json"
            data = {}
            try:
                data = json.loads(metadata.read_text(encoding="utf-8")) if _regular_file(root, metadata) else {}
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
            license_name = data.get("license", "Unknown") if isinstance(data.get("license"), str) else "Multiple/Unknown"
        results.append({**package, "license": license_name, "review_recommended": review})
    return {"dependencies": results, "review_count": sum(item["review_recommended"] for item in results), "note": "Unknown and non-permissive licenses need manual legal review."}


def permission_audit(root: Path) -> dict[str, Any]:
    findings = []
    package = root / "package.json"
    if _regular_file(root, package):
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
            for name, command in data.get("scripts", {}).items():
                if re.search(r"\b(curl|wget|powershell|bash|sudo|chmod|rm\s+-rf)\b", str(command), re.IGNORECASE):
                    findings.append({"file": "package.json", "setting": f"scripts.{name}", "reason": "Script invokes a shell, network fetch, elevated action, or broad deletion; review before running."})
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
    workflow_root = root / ".github" / "workflows"
    if workflow_root.is_dir() and not workflow_root.is_symlink() and not (root / ".github").is_symlink():
        for path, relative in _files(workflow_root, suffixes={".yml", ".yaml"}, limit=250):
            text = _read(path) or ""
            if re.search(r"(?m)^\s*permissions:\s*(?:write-all|\n\s+\w+:\s*write)", text):
                findings.append({"file": relative, "setting": "permissions", "reason": "Workflow grants write permissions; review whether each permission is necessary."})
            if "pull_request_target" in text and re.search(r"(?i)\b(?:run:|actions/checkout)\b", text):
                findings.append({"file": relative, "setting": "pull_request_target", "reason": "Privileged pull_request_target workflows require careful untrusted-code review."})
    return {"findings": findings, "scanned_sources": ["package.json scripts", ".github/workflows permissions and triggers"]}


def workflow_report(root: Path, *, content: str | None = None) -> dict[str, Any]:
    import yaml

    if content is not None:
        if len(content) > 100_000:
            raise ValueError("Workflow YAML must be smaller than 100 KB")
        try:
            document = yaml.safe_load(content)
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML: {exc}") from None
        if not isinstance(document, dict) or ("on" not in document and True not in document) or "jobs" not in document:
            raise ValueError("Workflow must define 'on' and 'jobs'")
        return {"valid": True, "workflow_name": document.get("name", "Unnamed workflow"), "jobs": list(document["jobs"].keys()) if isinstance(document["jobs"], dict) else []}
    workflows = []
    folder = root / ".github" / "workflows"
    if folder.is_dir() and not folder.is_symlink() and not (root / ".github").is_symlink():
        for path, relative in _files(folder, suffixes={".yml", ".yaml"}, limit=200):
            text = _read(path) or ""
            try:
                item = yaml.safe_load(text)
                workflows.append({"path": relative, "valid": isinstance(item, dict) and "jobs" in item, "name": item.get("name", path.name) if isinstance(item, dict) else path.name})
            except yaml.YAMLError as exc:
                workflows.append({"path": relative, "valid": False, "error": str(exc)[:300]})
    return {"workflows": workflows, "count": len(workflows)}


def coverage_report(root: Path) -> dict[str, Any]:
    xml_path = root / "coverage.xml"
    if not _regular_file(root, xml_path):
        return {"available": False, "message": "No coverage.xml found. Run your tests with coverage and save an XML report first."}
    if xml_path.stat().st_size > 2_000_000:
        raise ValueError("coverage.xml exceeds the 2 MB analysis limit")
    try:
        document = ET.parse(xml_path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise ValueError(f"Could not read coverage.xml: {exc}") from None
    files = []
    for item in document.iter("class"):
        lines = item.find("lines")
        if lines is None:
            continue
        missed = [line.attrib.get("number") for line in lines.findall("line") if line.attrib.get("hits") == "0"]
        files.append({"path": item.attrib.get("filename", ""), "coverage": round(float(item.attrib.get("line-rate", "0")) * 100, 1), "uncovered_lines": missed})
    return {"available": True, "line_rate": round(float(document.attrib.get("line-rate", "0")) * 100, 1), "files": files}


def environment_inventory(root: Path) -> dict[str, Any]:
    names = []
    for candidate in (root / ".env.example", root / ".env.template", root / ".env.sample"):
        text = _read(candidate) if _regular_file(root, candidate) else None
        if text:
            names.extend(match.group(1) for line in text.splitlines() if (match := re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line)))
    present = _regular_file(root, root / ".env")
    return {"template_keys": sorted(set(names)), "local_env_present": present, "secret_values_read": False, "message": "Environment values are never displayed or changed by this inventory."}


def task_inventory(root: Path) -> dict[str, Any]:
    tasks = []
    config = root / ".mantis" / "tasks.json"
    if _regular_file(root, config):
        try:
            document = json.loads(config.read_text(encoding="utf-8"))
            for task in document.get("tasks", []) if isinstance(document, dict) else []:
                if isinstance(task, dict) and isinstance(task.get("label"), str):
                    command = task.get("command", "")
                    tasks.append({"label": task["label"], "command": redact_secrets(str(command))[:500], "source": ".mantis/tasks.json"})
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pass
    package = root / "package.json"
    if _regular_file(root, package):
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
            for name, command in data.get("scripts", {}).items():
                tasks.append({"label": f"npm: {name}", "command": redact_secrets(str(command))[:500], "source": "package.json"})
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
    if (root / "tests").is_dir() or (root / "pytest.ini").is_file():
        tasks.append({"label": "pytest", "command": "python -m pytest -q", "source": "detected"})
    return {"tasks": tasks, "execution": "Tasks are listed only. Run them through Mantis Terminal, which remains the user's explicit command interface."}


def vulnerability_scan(root: Path, *, confirmed: bool) -> dict[str, Any]:
    if not confirmed:
        raise ValueError("Confirm access to the public package advisory service before scanning")
    scanner = shutil.which("pip-audit")
    if not scanner:
        return {"available": False, "message": "pip-audit is not installed. Install it separately, then retry after reviewing its permissions."}
    requirements = root / "requirements.txt"
    if not _regular_file(root, requirements):
        return {"available": False, "message": "No regular requirements.txt was found. Lockfile and npm scanning are not configured."}
    try:
        completed = subprocess.run([scanner, "--format=json", "--requirement", str(requirements)], cwd=root, capture_output=True, text=True, timeout=45, check=False, shell=False)
    except subprocess.TimeoutExpired:
        raise ValueError("Dependency advisory scan exceeded its 45 second limit") from None
    try:
        report = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError:
        raise ValueError(redact_secrets(completed.stderr or "pip-audit returned an invalid report")[:500]) from None
    vulnerabilities = []
    for dependency in report.get("dependencies", []) if isinstance(report, dict) else []:
        for issue in dependency.get("vulns", []):
            vulnerabilities.append({"package": dependency.get("name", ""), "version": dependency.get("version", ""), "id": issue.get("id", ""), "fix_versions": issue.get("fix_versions", [])})
    return {"available": True, "vulnerabilities": vulnerabilities[:500], "count": len(vulnerabilities), "exit_code": completed.returncode, "source": "pip-audit; public vulnerability advisory data"}


def log_view(root: Path, *, level: str = "", limit: int = 100) -> dict[str, Any]:
    lines = []
    normalized_level = level.upper().strip()
    for path, relative in _files(root, suffixes={".log"}, limit=200):
        text = _read(path) or ""
        for number, line in enumerate(text.splitlines(), start=1):
            if normalized_level and normalized_level not in line.upper():
                continue
            lines.append({"source": relative, "line": number, "text": redact_secrets(line)[:500]})
    return {"entries": lines[-max(1, min(limit, 500)):], "count": len(lines)}


def notebook_preview(root: Path, relative_path: str) -> dict[str, Any]:
    relative = Path(relative_path)
    if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ".ipynb":
        raise ValueError("Choose a workspace-relative .ipynb notebook path")
    raw_target = root / relative
    if not _regular_file(root, raw_target):
        raise ValueError("Notebook file must be a regular file inside the workspace")
    target = raw_target.resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        raise ValueError("Notebook path must stay inside the workspace") from None
    if target.stat().st_size > 2_000_000:
        raise ValueError("Notebook is linked or exceeds the 2 MB limit")
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read notebook: {exc}") from None
    cells = []
    for cell in document.get("cells", [])[:500]:
        outputs = []
        for output in cell.get("outputs", [])[:20]:
            data = output.get("data", {})
            text = "".join(data.get("text/plain", [])) if isinstance(data.get("text/plain"), list) else str(data.get("text/plain", ""))
            if text:
                outputs.append(redact_secrets(text)[:2000])
        source = "".join(cell.get("source", [])) if isinstance(cell.get("source", []), list) else str(cell.get("source", ""))
        cells.append({"type": cell.get("cell_type", "code"), "source": redact_secrets(source)[:10_000], "outputs": outputs})
    return {"path": relative.as_posix(), "cells": cells, "execution": "Notebook inspection is read-only; a sandboxed Jupyter kernel is not configured."}


def run_read_only(extension_id: str, root: Path, values: dict[str, Any]) -> dict[str, Any]:
    root = root.resolve(strict=True)
    if extension_id == "advanced-code-search":
        return advanced_search(root, str(values.get("query", "")), symbols=bool(values.get("symbols")), regex=bool(values.get("regex")))
    if extension_id == "secrets-detector":
        return scan_secrets(root)
    if extension_id == "code-quality-dashboard":
        return quality_report(root)
    if extension_id == "license-compliance-checker":
        return license_report(root)
    if extension_id == "dependency-manager":
        return dependency_inventory(root)
    if extension_id == "permission-auditor":
        return permission_audit(root)
    if extension_id == "github-actions-builder":
        return workflow_report(root, content=str(values["content"]) if isinstance(values.get("content"), str) else None)
    if extension_id == "cicd-pipeline-manager":
        return workflow_report(root)
    if extension_id == "environment-manager":
        return environment_inventory(root)
    if extension_id == "log-viewer":
        return log_view(root, level=str(values.get("level", "")))
    if extension_id == "code-coverage-analyzer":
        return coverage_report(root)
    if extension_id == "task-runner":
        return task_inventory(root)
    if extension_id == "jupyter-notebook-support":
        return notebook_preview(root, str(values.get("path", "")))
    raise ValueError("No read-only project action is registered for this extension")
