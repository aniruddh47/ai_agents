"""GitHub OAuth and API client for the single local workspace account."""

from __future__ import annotations

import asyncio
import base64
import os
import re
import sqlite3
import asyncio
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote, urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken


class GitHubIntegrationError(RuntimeError):
    pass


class GitHubIntegration:
    API = "https://api.github.com"
    AUTHORIZE = "https://github.com/login/oauth/authorize"
    TOKEN = "https://github.com/login/oauth/access_token"

    def __init__(self, settings: Any | None = None) -> None:
        self.client_id = (getattr(settings, "github_client_id", "") or os.getenv("GITHUB_CLIENT_ID", "")).strip()
        self.client_secret = (getattr(settings, "github_client_secret", "") or os.getenv("GITHUB_CLIENT_SECRET", "")).strip()
        self.redirect_uri = (
            getattr(settings, "github_callback_url", "")
            or getattr(settings, "github_oauth_redirect_uri", "")
            or os.getenv("GITHUB_CALLBACK_URL")
            or os.getenv("GITHUB_OAUTH_REDIRECT_URI")
            or "http://127.0.0.1:8001/api/v1/github/oauth/callback"
        ).strip()
        self.encryption_key = (getattr(settings, "github_token_encryption_key", "") or os.getenv("GITHUB_TOKEN_ENCRYPTION_KEY", "")).strip()
        self.database = Path(getattr(settings, "github_token_db_path", "") or os.getenv("GITHUB_TOKEN_DB_PATH", "instance/github.sqlite3")).expanduser().resolve()
        self._refresh_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        if not (self.client_id and self.client_secret and self.encryption_key):
            return False
        try:
            self._cipher()
        except GitHubIntegrationError:
            return False
        return True

    def _cipher(self) -> Fernet:
        if not self.encryption_key:
            raise GitHubIntegrationError("GITHUB_TOKEN_ENCRYPTION_KEY is not configured")
        try:
            return Fernet(self.encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            raise GitHubIntegrationError("GITHUB_TOKEN_ENCRYPTION_KEY must be a valid Fernet key") from None

    def _connect(self) -> sqlite3.Connection:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database, timeout=5)
        if os.name != "nt":
            try:
                self.database.chmod(0o600)
            except OSError:
                pass
        connection.execute("CREATE TABLE IF NOT EXISTS github_connection (id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, avatar_url TEXT NOT NULL, token BLOB NOT NULL, connected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(github_connection)")}
        if "refresh_token" not in columns:
            connection.execute("ALTER TABLE github_connection ADD COLUMN refresh_token BLOB")
        if "expires_at" not in columns:
            connection.execute("ALTER TABLE github_connection ADD COLUMN expires_at REAL")
        connection.commit()
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def account(self) -> dict[str, Any]:
        with self._connection() as connection:
            row = connection.execute("SELECT username, avatar_url, connected_at FROM github_connection WHERE id=1").fetchone()
        missing = [name for name, value in (("GITHUB_CLIENT_ID", self.client_id), ("GITHUB_CLIENT_SECRET", self.client_secret), ("GITHUB_TOKEN_ENCRYPTION_KEY", self.encryption_key)) if not value]
        configuration_error = ""
        if self.encryption_key:
            try:
                self._cipher()
            except GitHubIntegrationError as exc:
                configuration_error = str(exc)
        return {"configured": self.configured, "missing_configuration": missing, "configuration_error": configuration_error, "connected": bool(row), "username": row[0] if row else "", "avatar_url": row[1] if row else "", "connected_at": row[2] if row else ""}

    def authorization_url(self, state: str, *, select_account: bool = False) -> str:
        if not self.configured:
            raise GitHubIntegrationError("Configure GitHub OAuth credentials and a token encryption key on the server")
        parameters = {"client_id": self.client_id, "redirect_uri": self.redirect_uri, "scope": "repo read:user workflow notifications offline_access", "state": state}
        if select_account:
            parameters["prompt"] = "select_account"
        return self.AUTHORIZE + "?" + urlencode(parameters)

    async def connect(self, code: str) -> dict[str, Any]:
        if not self.configured:
            raise GitHubIntegrationError("GitHub OAuth is not configured on the server")
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                token_response = await client.post(self.TOKEN, headers={**headers, "Accept": "application/json"}, data={"client_id": self.client_id, "client_secret": self.client_secret, "code": code, "redirect_uri": self.redirect_uri})
                token_response.raise_for_status()
                token_data = token_response.json()
                token = token_data.get("access_token")
                if not token:
                    raise GitHubIntegrationError("GitHub did not return an access token")
                profile_response = await client.get(f"{self.API}/user", headers={**headers, "Authorization": f"Bearer {token}"})
                profile_response.raise_for_status()
                profile = profile_response.json()
        except httpx.HTTPError:
            raise GitHubIntegrationError("GitHub OAuth request failed; check the server logs and OAuth callback settings") from None
        username = str(profile.get("login", ""))
        if not username:
            raise GitHubIntegrationError("GitHub profile response did not include a username")
        encrypted = self._cipher().encrypt(token.encode("utf-8"))
        refresh_token = token_data.get("refresh_token")
        encrypted_refresh = self._cipher().encrypt(str(refresh_token).encode("utf-8")) if refresh_token else None
        expires_in = token_data.get("expires_in")
        expires_at = time.time() + int(expires_in) if expires_in else None
        with self._connection() as connection:
            connection.execute("INSERT INTO github_connection (id, username, avatar_url, token, refresh_token, expires_at) VALUES (1, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET username=excluded.username, avatar_url=excluded.avatar_url, token=excluded.token, refresh_token=excluded.refresh_token, expires_at=excluded.expires_at, connected_at=CURRENT_TIMESTAMP", (username, str(profile.get("avatar_url", "")), encrypted, encrypted_refresh, expires_at))
        return self.account()

    async def disconnect(self) -> bool:
        revoked = False
        try:
            token = self._token()
            if self.client_id and self.client_secret:
                async with httpx.AsyncClient(timeout=15) as client:
                    response = await client.delete(f"{self.API}/applications/{self.client_id}/token", auth=(self.client_id, self.client_secret), headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, json={"access_token": token})
                    revoked = response.status_code in (204, 404)
        except (GitHubIntegrationError, httpx.HTTPError):
            revoked = False
        with self._connection() as connection:
            connection.execute("DELETE FROM github_connection WHERE id=1")
        return revoked

    def _token(self) -> str:
        with self._connection() as connection:
            row = connection.execute("SELECT token FROM github_connection WHERE id=1").fetchone()
        if not row:
            raise GitHubIntegrationError("Connect a GitHub account first")
        try:
            return self._cipher().decrypt(row[0]).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError):
            raise GitHubIntegrationError("Stored GitHub credentials cannot be decrypted; reconnect the account") from None

    async def _refresh_access_token(self, failed_token: str) -> str:
        async with self._refresh_lock:
            with self._connection() as connection:
                row = connection.execute("SELECT token, refresh_token FROM github_connection WHERE id=1").fetchone()
            if not row:
                raise GitHubIntegrationError("Connect a GitHub account first")
            try:
                current = self._cipher().decrypt(row[0]).decode("utf-8")
                if current != failed_token:
                    return current
                refresh_token = self._cipher().decrypt(row[1]).decode("utf-8") if row[1] else ""
            except (InvalidToken, UnicodeDecodeError):
                raise GitHubIntegrationError("Stored GitHub credentials cannot be decrypted; reconnect the account") from None
            if not refresh_token:
                raise GitHubIntegrationError("GitHub authorization expired or was revoked; reconnect the account")
            try:
                async with httpx.AsyncClient(timeout=20) as client:
                    response = await client.post(self.TOKEN, headers={"Accept": "application/json"}, data={"client_id": self.client_id, "client_secret": self.client_secret, "grant_type": "refresh_token", "refresh_token": refresh_token})
                    response.raise_for_status()
                    data = response.json()
            except httpx.HTTPError:
                raise GitHubIntegrationError("Could not refresh GitHub authorization; reconnect the account") from None
            new_token = data.get("access_token")
            new_refresh = data.get("refresh_token")
            if not new_token or not new_refresh:
                raise GitHubIntegrationError("GitHub authorization expired or was revoked; reconnect the account")
            cipher = self._cipher()
            expires_in = data.get("expires_in")
            expires_at = time.time() + int(expires_in) if expires_in else None
            with self._connection() as connection:
                connection.execute("UPDATE github_connection SET token=?, refresh_token=?, expires_at=? WHERE id=1", (cipher.encrypt(str(new_token).encode()), cipher.encrypt(str(new_refresh).encode()), expires_at))
            return str(new_token)

    async def api(self, method: str, path: str, **kwargs: Any) -> Any:
        token = self._token()
        headers = kwargs.pop("headers", {})
        headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            async with httpx.AsyncClient(timeout=25) as client:
                response = await client.request(method, f"{self.API}{path}", headers={**headers, "Authorization": f"Bearer {token}"}, **kwargs)
                if response.status_code == 401:
                    token = await self._refresh_access_token(token)
                    response = await client.request(method, f"{self.API}{path}", headers={**headers, "Authorization": f"Bearer {token}"}, **kwargs)
                    if response.status_code == 401:
                        raise GitHubIntegrationError("GitHub authorization expired or was revoked; reconnect the account")
                response.raise_for_status()
                return response.json() if response.content else {}
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429 or (status == 403 and exc.response.headers.get("x-ratelimit-remaining") == "0"):
                reset = exc.response.headers.get("x-ratelimit-reset", "")
                suffix = f" Retry after Unix time {reset}." if reset.isdigit() else ""
                raise GitHubIntegrationError("GitHub API rate limit reached." + suffix) from None
            if status == 403:
                raise GitHubIntegrationError("GitHub denied this action; check repository access and OAuth permissions") from None
            raise GitHubIntegrationError(f"GitHub API returned HTTP {status}") from None
        except httpx.HTTPError:
            raise GitHubIntegrationError("GitHub API request failed") from None

    async def repositories(self, search: str = "") -> list[dict[str, Any]]:
        values = []
        for page in range(1, 11):
            batch = await self.api("GET", "/user/repos", params={"per_page": 100, "page": page, "sort": "updated", "affiliation": "owner,collaborator,organization_member"})
            values.extend(batch)
            if len(batch) < 100:
                break
        search = search.casefold().strip()
        result = []
        for repo in values:
            if search and search not in (repo.get("full_name", "") + " " + repo.get("description", "")).casefold():
                continue
            result.append({"id": repo["id"], "name": repo["name"], "full_name": repo["full_name"], "description": repo.get("description") or "", "private": bool(repo.get("private")), "default_branch": repo.get("default_branch") or "", "updated_at": repo.get("updated_at") or "", "html_url": repo.get("html_url") or "", "language": repo.get("language") or "", "stars": int(repo.get("stargazers_count") or 0), "forks": int(repo.get("forks_count") or 0), "open_issues": int(repo.get("open_issues_count") or 0), "permissions": repo.get("permissions") or {}})
        return result

    async def repository_context(self, repository: str, max_files: int = 14, max_chars: int = 30_000) -> str:
        """Fetch bounded, non-obvious-secret source context for AI documentation."""
        root = self._repo_path(repository)
        metadata = await self.api("GET", root)
        branch = metadata.get("default_branch") or "main"
        tree_data = await self.api("GET", f"{root}/git/trees/{quote(branch, safe='')}", params={"recursive": "1"})
        paths = [item for item in tree_data.get("tree", []) if item.get("type") == "blob"]
        blocked_names = {".env", "credentials", "id_rsa", "id_ed25519", "service-account.json"}
        blocked_suffixes = (".pem", ".key", ".p12", ".pfx")
        candidates = []
        preferred = {"readme.md": 100, "pyproject.toml": 90, "package.json": 90, "go.mod": 90,
                     "cargo.toml": 90, "requirements.txt": 80, "main.py": 60, "app.py": 50}
        for item in paths:
            path = str(item.get("path") or "")
            name = path.rsplit("/", 1)[-1].casefold()
            if not path or any(part.startswith(".") and part not in {".github"} for part in path.split("/")):
                continue
            if name in blocked_names or name.startswith(".env.") and name != ".env.example" or name.endswith(blocked_suffixes):
                continue
            if int(item.get("size") or 0) > 100_000:
                continue
            candidates.append(item)
        candidates.sort(key=lambda item: (-preferred.get(str(item["path"]).rsplit("/", 1)[-1].casefold(), 0),
                                          str(item["path"]).count("/"), str(item["path"]).casefold()))
        selected = candidates[:max(1, min(max_files, 20))]
        chunks, size = [], 0
        for item in selected:
            path = str(item["path"])
            try:
                data = await self.api("GET", f"{root}/contents/{quote(path, safe='/')}", params={"ref": branch})
                if data.get("encoding") != "base64":
                    continue
                content = base64.b64decode(data.get("content", ""), validate=False).decode("utf-8")
            except (GitHubIntegrationError, ValueError, UnicodeError):
                continue
            if "\x00" in content:
                continue
            remaining = max_chars - size
            if remaining <= 0:
                break
            excerpt = content[:min(remaining, 6000)]
            chunks.append(f"\n--- {path} ---\n{excerpt}")
            size += len(excerpt)
        file_tree = "\n".join(str(item.get("path")) for item in paths[:1200])
        return f"Repository {repository}, default branch {branch}\nFile tree (truncated):\n{file_tree}\n\nSelected files:{''.join(chunks)}"

    async def create_repository(self, name: str, description: str, private: bool) -> dict[str, Any]:
        repo = await self.api("POST", "/user/repos", json={"name": name, "description": description, "private": private, "auto_init": True})
        return {"id": repo["id"], "name": repo["name"], "full_name": repo["full_name"], "private": bool(repo.get("private")), "default_branch": repo.get("default_branch") or "", "html_url": repo.get("html_url") or ""}

    @staticmethod
    def _repo_path(full_name: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", full_name):
            raise GitHubIntegrationError("Repository must be given as owner/name")
        return "/repos/" + full_name

    async def branches(self, repository: str) -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + "/branches", params={"per_page": 100})
        return [{"name": item["name"], "protected": bool(item.get("protected"))} for item in values]

    async def commits(self, repository: str, branch: str = "") -> list[dict[str, Any]]:
        params: dict[str, Any] = {"per_page": 50}
        if branch:
            params["sha"] = branch
        values = await self.api("GET", self._repo_path(repository) + "/commits", params=params)
        return [{"sha": item.get("sha", ""), "short_sha": str(item.get("sha", ""))[:7], "message": (item.get("commit", {}).get("message", "").splitlines() or [""])[0], "author": (item.get("author") or {}).get("login") or item.get("commit", {}).get("author", {}).get("name", ""), "date": item.get("commit", {}).get("author", {}).get("date", ""), "html_url": item.get("html_url", "")} for item in values]

    async def compare_branches(self, repository: str, base: str, head: str) -> dict[str, Any]:
        compare_path = f"{self._repo_path(repository)}/compare/{quote(base, safe='')}...{quote(head, safe='')}"
        value = await self.api("GET", compare_path)
        commits = value.get("commits", [])
        return {"status": value.get("status", "unknown"), "ahead_by": value.get("ahead_by", 0), "behind_by": value.get("behind_by", 0), "total_commits": value.get("total_commits", len(commits)), "commits": [{"sha": item.get("sha", ""), "message": (item.get("commit", {}).get("message", "").splitlines() or [""])[0], "author": (item.get("author") or {}).get("login") or item.get("commit", {}).get("author", {}).get("name", ""), "html_url": item.get("html_url", "")} for item in commits[:50]]}

    async def collaborators(self, repository: str) -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + "/collaborators", params={"per_page": 100})
        return [{"login": item.get("login", ""), "avatar_url": item.get("avatar_url", ""), "html_url": item.get("html_url", ""), "permission": item.get("role_name") or item.get("permissions", {}).get("admin") and "admin" or item.get("permissions", {}).get("push") and "write" or item.get("permissions", {}).get("triage") and "triage" or item.get("permissions", {}).get("pull") and "read" or "unknown"} for item in values]

    async def repository_insights(self, repository: str) -> dict[str, Any]:
        root = self._repo_path(repository)
        metadata, contributors, commits = await asyncio.gather(
            self.api("GET", root),
            self.api("GET", root + "/contributors", params={"per_page": 100}),
            self.api("GET", root + "/commits", params={"per_page": 30}),
        )
        return {"stars": int(metadata.get("stargazers_count") or 0), "forks": int(metadata.get("forks_count") or 0), "watchers": int(metadata.get("subscribers_count") or metadata.get("watchers_count") or 0), "open_issues": int(metadata.get("open_issues_count") or 0), "contributors": len(contributors), "top_contributors": [{"login": item.get("login", ""), "contributions": item.get("contributions", 0), "html_url": item.get("html_url", "")} for item in contributors[:10]], "recent_commit_count": len(commits), "recent_commits": [{"sha": item.get("sha", ""), "message": (item.get("commit", {}).get("message", "").splitlines() or [""])[0], "date": item.get("commit", {}).get("author", {}).get("date", "")} for item in commits[:10]]}

    async def create_branch(self, repository: str, name: str) -> dict[str, str]:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", name) or name.endswith(("/", ".")) or ".." in name or "//" in name or "@{" in name:
            raise GitHubIntegrationError("Enter a valid branch name")
        root = self._repo_path(repository)
        repo = await self.api("GET", root)
        source = str(repo.get("default_branch") or "main")
        ref = await self.api("GET", f"{root}/git/ref/heads/{quote(source, safe='')}")
        created = await self.api("POST", f"{root}/git/refs", json={"ref": f"refs/heads/{name}", "sha": ref["object"]["sha"]})
        return {"name": name, "sha": str(created.get("object", {}).get("sha", ""))}

    async def pull_requests(self, repository: str, state: str = "open") -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + "/pulls", params={"state": state, "sort": "updated", "direction": "desc", "per_page": 100})
        return [{"number": item["number"], "title": item["title"], "body": item.get("body") or "", "state": item["state"], "draft": bool(item.get("draft")), "author": item.get("user", {}).get("login", ""), "head": item.get("head", {}).get("ref", ""), "base": item.get("base", {}).get("ref", ""), "updated_at": item.get("updated_at", ""), "html_url": item.get("html_url", ""), "mergeable": item.get("mergeable"), "merged": bool(item.get("merged"))} for item in values]

    async def pull_request_details(self, repository: str, number: int) -> dict[str, Any]:
        root = self._repo_path(repository) + f"/pulls/{number}"
        item, files, reviews = await asyncio.gather(
            self.api("GET", root),
            self.api("GET", root + "/files", params={"per_page": 100}),
            self.api("GET", root + "/reviews", params={"per_page": 100}),
        )
        return {
            "number": item["number"], "title": item["title"], "body": item.get("body") or "",
            "state": item["state"], "author": item.get("user", {}).get("login", ""),
            "head": item.get("head", {}).get("ref", ""), "base": item.get("base", {}).get("ref", ""),
            "html_url": item.get("html_url", ""), "mergeable": item.get("mergeable"),
            "files": [{"path": f.get("filename", ""), "status": f.get("status", ""), "additions": f.get("additions", 0), "deletions": f.get("deletions", 0), "patch": (f.get("patch") or "")[:20000]} for f in files],
            "reviews": [{"author": review.get("user", {}).get("login", ""), "state": review.get("state", ""), "submitted_at": review.get("submitted_at", ""), "body": review.get("body", "")[:2000]} for review in reviews],
        }

    async def create_pull_request(self, repository: str, title: str, body: str, head: str, base: str, draft: bool = False) -> dict[str, Any]:
        item = await self.api("POST", self._repo_path(repository) + "/pulls", json={"title": title, "body": body, "head": head, "base": base, "draft": draft})
        return {"number": item["number"], "title": item["title"], "state": item["state"], "html_url": item["html_url"]}

    async def update_pull_request(self, repository: str, number: int, state: str) -> dict[str, Any]:
        if state not in {"open", "closed"}:
            raise GitHubIntegrationError("Pull request state must be open or closed")
        item = await self.api("PATCH", self._repo_path(repository) + f"/pulls/{number}", json={"state": state})
        return {"number": item["number"], "state": item["state"], "html_url": item.get("html_url", "")}

    async def pull_request_comments(self, repository: str, number: int) -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + f"/issues/{number}/comments", params={"per_page": 100})
        return [{"id": item["id"], "author": item.get("user", {}).get("login", ""), "body": item.get("body", ""), "created_at": item.get("created_at", ""), "html_url": item.get("html_url", "")} for item in values]

    async def add_pull_request_comment(self, repository: str, number: int, body: str) -> dict[str, Any]:
        item = await self.api("POST", self._repo_path(repository) + f"/issues/{number}/comments", json={"body": body})
        return {"id": item["id"], "body": item.get("body", ""), "created_at": item.get("created_at", "")}

    async def review_pull_request(self, repository: str, number: int, event: str, body: str = "") -> dict[str, Any]:
        if event not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
            raise GitHubIntegrationError("Review event must be APPROVE, REQUEST_CHANGES, or COMMENT")
        item = await self.api("POST", self._repo_path(repository) + f"/pulls/{number}/reviews", json={"event": event, "body": body})
        return {"id": item["id"], "state": item.get("state", ""), "html_url": item.get("html_url", "")}

    async def merge_pull_request(self, repository: str, number: int, method: str = "merge") -> dict[str, Any]:
        if method not in {"merge", "squash", "rebase"}:
            raise GitHubIntegrationError("Merge method must be merge, squash, or rebase")
        return await self.api("PUT", self._repo_path(repository) + f"/pulls/{number}/merge", json={"merge_method": method})

    async def issues(self, repository: str, state: str = "open", search: str = "") -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + "/issues", params={"state": state, "sort": "updated", "direction": "desc", "per_page": 100})
        search = search.casefold().strip()
        return [{"number": item["number"], "title": item["title"], "body": item.get("body") or "", "state": item["state"], "author": item.get("user", {}).get("login", ""), "labels": [label.get("name", "") for label in item.get("labels", [])], "updated_at": item.get("updated_at", ""), "html_url": item.get("html_url", "")} for item in values if "pull_request" not in item and (not search or search in f"{item.get('number', '')} {item.get('title', '')} {item.get('body', '')} {item.get('user', {}).get('login', '')}".casefold())]

    async def create_issue(self, repository: str, title: str, body: str, labels: list[str], assignees: list[str]) -> dict[str, Any]:
        item = await self.api("POST", self._repo_path(repository) + "/issues", json={"title": title, "body": body, "labels": labels, "assignees": assignees})
        return {"number": item["number"], "title": item["title"], "state": item["state"], "html_url": item["html_url"]}

    async def update_issue(self, repository: str, number: int, state: str, title: str | None = None, body: str | None = None, labels: list[str] | None = None, assignees: list[str] | None = None) -> dict[str, Any]:
        if state not in {"open", "closed"}:
            raise GitHubIntegrationError("Issue state must be open or closed")
        values: dict[str, Any] = {"state": state}
        if title is not None:
            values["title"] = title
        if body is not None:
            values["body"] = body
        if labels is not None:
            values["labels"] = labels
        if assignees is not None:
            values["assignees"] = assignees
        item = await self.api("PATCH", self._repo_path(repository) + f"/issues/{number}", json=values)
        return {"number": item["number"], "state": item["state"], "html_url": item.get("html_url", "")}

    async def comment_issue(self, repository: str, number: int, body: str) -> dict[str, Any]:
        item = await self.api("POST", self._repo_path(repository) + f"/issues/{number}/comments", json={"body": body})
        return {"id": item["id"], "body": item.get("body", ""), "created_at": item.get("created_at", "")}

    async def workflows_and_runs(self, repository: str) -> dict[str, Any]:
        root = self._repo_path(repository)
        workflows = await self.api("GET", root + "/actions/workflows", params={"per_page": 100})
        runs = await self.api("GET", root + "/actions/runs", params={"per_page": 30})
        return {"workflows": [{"id": w["id"], "name": w.get("name") or w.get("path", "Workflow"), "path": w.get("path", ""), "state": w.get("state", "") } for w in workflows.get("workflows", [])], "runs": [{"id": r["id"], "name": r.get("name", ""), "event": r.get("event", ""), "status": r.get("status", ""), "conclusion": r.get("conclusion") or "", "branch": r.get("head_branch", ""), "created_at": r.get("created_at", ""), "html_url": r.get("html_url", "")} for r in runs.get("workflow_runs", [])]}

    async def workflow_jobs(self, repository: str, run_id: int) -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + f"/actions/runs/{run_id}/jobs", params={"per_page": 100})
        return [{"id": job["id"], "name": job.get("name", ""), "status": job.get("status", ""), "conclusion": job.get("conclusion") or "", "started_at": job.get("started_at") or "", "completed_at": job.get("completed_at") or "", "html_url": job.get("html_url", ""), "steps": [{"name": step.get("name", ""), "status": step.get("status", ""), "conclusion": step.get("conclusion") or ""} for step in job.get("steps", [])]} for job in values.get("jobs", [])]

    async def workflow_run_logs(self, repository: str, run_id: int) -> str:
        token = self._token()
        url = f"{self.API}{self._repo_path(repository)}/actions/runs/{run_id}/logs"
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                response = await client.get(url, headers={**headers, "Authorization": f"Bearer {token}"})
                if response.status_code == 401:
                    token = await self._refresh_access_token(token)
                    response = await client.get(url, headers={**headers, "Authorization": f"Bearer {token}"})
                    if response.status_code == 401:
                        raise GitHubIntegrationError("GitHub authorization expired or was revoked; reconnect the account")
                if response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0":
                    raise GitHubIntegrationError("GitHub API rate limit reached while reading workflow logs")
                if response.status_code not in {200, 302}:
                    raise GitHubIntegrationError(f"GitHub workflow logs returned HTTP {response.status_code}")
                if response.status_code == 302:
                    download_url = response.headers.get("location", "")
                    if not download_url.startswith("https://"):
                        raise GitHubIntegrationError("GitHub returned an invalid workflow log download link")
                    response = await client.get(download_url)
                    response.raise_for_status()
                if len(response.content) > 20_000_000:
                    raise GitHubIntegrationError("Workflow log archive exceeds the 20 MB limit")
                from io import BytesIO
                from zipfile import BadZipFile, ZipFile
                try:
                    with ZipFile(BytesIO(response.content)) as archive:
                        excerpts = []
                        total = 0
                        for name in archive.namelist():
                            if name.endswith("/"):
                                continue
                            data = archive.read(name)
                            remaining = 100_000 - total
                            if remaining <= 0:
                                break
                            content = data[:remaining].decode("utf-8", errors="replace")
                            excerpts.append(f"===== {name} =====\n{content}")
                            total += len(content)
                        return "\n\n".join(excerpts) or "No text log entries were available."
                except BadZipFile:
                    return response.content[:100_000].decode("utf-8", errors="replace")
        except GitHubIntegrationError:
            raise
        except httpx.HTTPError:
            raise GitHubIntegrationError("GitHub workflow log request failed") from None

    async def dispatch_workflow(self, repository: str, workflow: str, ref: str, inputs: dict[str, str]) -> None:
        await self.api("POST", self._repo_path(repository) + f"/actions/workflows/{workflow}/dispatches", json={"ref": ref, "inputs": inputs})

    async def update_workflow_run(self, repository: str, run_id: int, action: str) -> None:
        if action not in {"cancel", "rerun-failed-jobs"}:
            raise GitHubIntegrationError("Unsupported workflow run action")
        await self.api("POST", self._repo_path(repository) + f"/actions/runs/{run_id}/{action}")

    async def releases(self, repository: str) -> list[dict[str, Any]]:
        values = await self.api("GET", self._repo_path(repository) + "/releases", params={"per_page": 100})
        return [{"id": item["id"], "tag_name": item.get("tag_name", ""), "name": item.get("name") or item.get("tag_name", ""), "body": item.get("body") or "", "draft": bool(item.get("draft")), "prerelease": bool(item.get("prerelease")), "published_at": item.get("published_at") or "", "html_url": item.get("html_url", ""), "assets": [{"name": asset.get("name", ""), "download_count": asset.get("download_count", 0), "browser_download_url": asset.get("browser_download_url", "")} for asset in item.get("assets", [])]} for item in values]

    async def create_release(self, repository: str, tag: str, name: str, body: str, draft: bool, prerelease: bool) -> dict[str, Any]:
        item = await self.api("POST", self._repo_path(repository) + "/releases", json={"tag_name": tag, "name": name, "body": body, "draft": draft, "prerelease": prerelease})
        return {"id": item["id"], "tag_name": item.get("tag_name", ""), "html_url": item.get("html_url", "")}

    async def update_release(self, repository: str, release_id: int, tag: str, name: str, body: str, draft: bool, prerelease: bool) -> dict[str, Any]:
        item = await self.api("PATCH", self._repo_path(repository) + f"/releases/{release_id}", json={"tag_name": tag, "name": name, "body": body, "draft": draft, "prerelease": prerelease})
        return {"id": item["id"], "tag_name": item.get("tag_name", ""), "name": item.get("name", ""), "html_url": item.get("html_url", "")}

    async def delete_release(self, repository: str, release_id: int) -> None:
        await self.api("DELETE", self._repo_path(repository) + f"/releases/{release_id}")

    async def notifications(self) -> list[dict[str, Any]]:
        values = await self.api("GET", "/notifications", params={"all": "true", "per_page": 50})
        return [{"id": str(item["id"]), "unread": bool(item.get("unread")), "reason": item.get("reason", ""), "updated_at": item.get("updated_at", ""), "title": item.get("subject", {}).get("title", ""), "type": item.get("subject", {}).get("type", ""), "url": item.get("subject", {}).get("url", ""), "repository": item.get("repository", {}).get("full_name", ""), "html_url": item.get("repository", {}).get("html_url", "")} for item in values]

    async def mark_notification_read(self, thread_id: str) -> None:
        if not re.fullmatch(r"\d{1,20}", thread_id):
            raise GitHubIntegrationError("Notification thread ID must be numeric")
        await self.api("PATCH", f"/notifications/threads/{thread_id}")
