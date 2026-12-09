"""Pure helpers for the Mantis Development Agent."""

from pathlib import Path


def language_for_path(path: str) -> str:
    if Path(path).name.lower() == "dockerfile":
        return "dockerfile"
    suffix = Path(path).suffix.lower()
    return {
        ".py": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".html": "html",
        ".css": "css",
        ".scss": "scss",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".xml": "xml",
        ".sql": "sql",
        ".md": "markdown",
        ".java": "java",
        ".kt": "kotlin",
        ".cpp": "cpp",
        ".cc": "cpp",
        ".c": "c",
        ".h": "cpp",
        ".hpp": "cpp",
        ".ps1": "powershell",
        ".sh": "shell",
        ".bash": "shell",
        ".go": "go",
        ".rs": "rust",
        ".toml": "ini",
        ".txt": "plaintext",
    }.get(suffix, "plaintext")

