"""Safe local productivity services for the Mantis workspace."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from backend.services.workspace_service import WorkspaceError, WorkspaceService


class ProductivityError(WorkspaceError):
    code = "productivity_error"


TEMPLATES: dict[str, dict[str, Any]] = {
    "python-cli": {
        "name": "Python CLI",
        "description": "A small Python command-line project.",
        "files": {
            "main.py": "def main() -> None:\n    print(\"Hello from Mantis\")\n\n\nif __name__ == \"__main__\":\n    main()\n",
            "README.md": "# Python CLI\n\nRun `python main.py`.\n",
            "requirements.txt": "",
        },
    },
    "fastapi": {
        "name": "FastAPI",
        "description": "A minimal FastAPI application.",
        "files": {
            "app/__init__.py": "",
            "app/main.py": "from fastapi import FastAPI\n\napp = FastAPI(title=\"Mantis project\")\n\n\n@app.get(\"/\")\ndef root() -> dict[str, str]:\n    return {\"status\": \"ok\"}\n",
            "requirements.txt": "fastapi\nuvicorn\n",
            "README.md": "# FastAPI\n\nRun `uvicorn app.main:app --reload`.\n",
        },
    },
    "react-vite": {
        "name": "React + Vite",
        "description": "A minimal React TypeScript starter without installed dependencies.",
        "files": {
            "package.json": json.dumps({"private": True, "scripts": {"dev": "vite", "build": "vite build"}, "dependencies": {"react": "latest", "react-dom": "latest"}, "devDependencies": {"@vitejs/plugin-react": "latest", "vite": "latest", "typescript": "latest"}}, indent=2) + "\n",
            "index.html": "<div id=\"root\"></div><script type=\"module\" src=\"/src/main.tsx\"></script>\n",
            "src/main.tsx": "import { createRoot } from \"react-dom/client\";\n\ncreateRoot(document.getElementById(\"root\")!).render(<h1>Hello from Mantis</h1>);\n",
            "README.md": "# React + Vite\n\nRun `npm install` after reviewing the generated package manifest.\n",
        },
    },
    "node-script": {
        "name": "Node Script",
        "description": "A simple Node.js script project.",
        "files": {
            "package.json": json.dumps({"private": True, "type": "module", "scripts": {"start": "node index.js"}}, indent=2) + "\n",
            "index.js": "console.log(\"Hello from Mantis\");\n",
            "README.md": "# Node Script\n\nRun `node index.js`.\n",
        },
    },
}


class ProductivityService:
    todo_pattern = re.compile(r"\b(TODO|FIXME)\b(?::?\s*(.*))?", re.IGNORECASE)

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def templates(self) -> list[dict[str, Any]]:
        return [{"id": key, "name": value["name"], "description": value["description"]} for key, value in TEMPLATES.items()]

    def create_template(self, workspace_id: str, template_id: str, target_path: str) -> list[str]:
        template = TEMPLATES.get(template_id)
        if template is None:
            raise ProductivityError("Unknown project template", code="unknown_template")
        normalized = target_path.replace("\\", "/").strip("/")
        if not normalized or normalized in {".", ".."} or any(part in {"", ".", ".."} for part in normalized.split("/")):
            raise ProductivityError("Project path must be workspace-relative", code="invalid_path")
        target = self.workspace_service.safe_path(workspace_id, normalized)
        if target.exists():
            raise ProductivityError("The project target already exists", code="already_exists")
        root = self.workspace_service.root_for(workspace_id)
        created: list[str] = []
        try:
            target.mkdir(parents=True)
            for relative, content in template["files"].items():
                path = f"{normalized}/{relative}"
                self.workspace_service.create_file(workspace_id, path, content)
                created.append(path)
        except Exception:
            if target.exists() and target != root:
                import shutil
                shutil.rmtree(target, ignore_errors=True)
            raise
        return created

    def dependencies(self, workspace_id: str) -> list[dict[str, Any]]:
        root = self.workspace_service.root_for(workspace_id)
        result: list[dict[str, Any]] = []
        requirements = root / "requirements.txt"
        if requirements.is_file():
            content, _ = self.workspace_service.read_file(workspace_id, "requirements.txt")
            packages = [line.strip() for line in content.splitlines() if line.strip() and not line.lstrip().startswith(("#", "-"))]
            result.append({"manifest": "requirements.txt", "manager": "pip", "dependencies": packages, "install_command": ["python", "-m", "pip", "install", "-r", "requirements.txt"], "outdated_status": "not_checked"})
        package_json = root / "package.json"
        if package_json.is_file():
            content, _ = self.workspace_service.read_file(workspace_id, "package.json")
            try:
                data = json.loads(content)
            except json.JSONDecodeError as exc:
                raise ProductivityError("package.json is invalid JSON", code="invalid_manifest") from exc
            dependencies = [*data.get("dependencies", {}).keys(), *data.get("devDependencies", {}).keys()]
            result.append({"manifest": "package.json", "manager": "npm", "dependencies": dependencies, "install_command": ["npm", "install"], "outdated_status": "not_checked"})
        pyproject = root / "pyproject.toml"
        if pyproject.is_file():
            content, _ = self.workspace_service.read_file(workspace_id, "pyproject.toml")
            result.append({"manifest": "pyproject.toml", "manager": "python", "dependencies": self._toml_dependencies(content), "install_command": ["python", "-m", "pip", "install", "."], "outdated_status": "not_checked"})
        return result

    @staticmethod
    def _toml_dependencies(content: str) -> list[str]:
        match = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", content)
        return re.findall(r"[\"']([^\"']+)[\"']", match.group(1)) if match else []

    def todos(self, workspace_id: str) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for item in self.workspace_service.list_files(workspace_id):
            if item.kind != "file":
                continue
            try:
                content, _ = self.workspace_service.read_file(workspace_id, item.path)
            except WorkspaceError:
                continue
            for line_number, line in enumerate(content.splitlines(), 1):
                match = self.todo_pattern.search(line)
                if match:
                    result.append({"path": item.path, "line": line_number, "kind": match.group(1).upper(), "text": (match.group(2) or line.strip())[:500]})
        return result[:500]
