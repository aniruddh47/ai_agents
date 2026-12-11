"""MockTransport tests for GitHub REST contracts; these are not live API tests."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import json
from cryptography.fernet import Fernet

from backend.integrations.github import GitHubIntegration


class GitHubIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.key = Fernet.generate_key().decode()
        self.env = patch.dict(os.environ, {
            "GITHUB_CLIENT_ID": "test-client",
            "GITHUB_CLIENT_SECRET": "test-secret",
            "GITHUB_CALLBACK_URL": "http://127.0.0.1:8000/api/github/oauth/callback",
            "GITHUB_TOKEN_ENCRYPTION_KEY": self.key,
            "GITHUB_TOKEN_DB_PATH": str(Path(self.temp.name) / "github.sqlite3"),
        })
        self.env.start()
        self.integration = GitHubIntegration()
        self.expired_access_token = False
        with self.integration._connection() as connection:
            encrypted = Fernet(self.key.encode()).encrypt(b"test-access-token")
            connection.execute("INSERT INTO github_connection (id, username, avatar_url, token) VALUES (1, 'tester', '', ?)", (encrypted,))
        self.handler = self.handle
        self.real_async_client = httpx.AsyncClient
        self.http = patch("backend.integrations.github.httpx.AsyncClient", side_effect=self.client)
        self.http.start()

    def tearDown(self) -> None:
        self.http.stop()
        self.env.stop()
        self.temp.cleanup()

    def client(self, *args, **kwargs):
        return self.real_async_client(*args, transport=httpx.MockTransport(self.handler), **kwargs)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/login/oauth/access_token" and request.method == "POST":
            form = parse_qs(request.content.decode())
            self.assertEqual(form["grant_type"], ["refresh_token"])
            self.assertEqual(form["refresh_token"], ["test-refresh-token"])
            return httpx.Response(200, json={"access_token": "fresh-access-token", "refresh_token": "fresh-refresh-token", "expires_in": 28800})
        if self.expired_access_token and path == "/user/repos" and request.headers.get("Authorization") == "Bearer test-access-token":
            return httpx.Response(401, json={"message": "Bad credentials"})
        if path == "/user/repos":
            return httpx.Response(200, json=[{"id": 4, "name": "demo", "full_name": "owner/demo", "private": True, "default_branch": "main", "permissions": {"admin": True}}])
        if path == "/repos/owner/demo" and request.method == "GET":
            return httpx.Response(200, json={"stargazers_count": 12, "forks_count": 3, "watchers_count": 12, "subscribers_count": 5, "open_issues_count": 2})
        if path == "/repos/owner/demo/commits":
            return httpx.Response(200, json=[{"sha": "abcdef1234567", "commit": {"message": "Add feature\nDetails", "author": {"name": "Contributor", "date": "2025-01-02T00:00:00Z"}}, "author": None, "html_url": "https://github.com/owner/demo/commit/abcdef1234567"}])
        if path == "/repos/owner/demo/compare/main...feature":
            return httpx.Response(200, json={"status": "ahead", "ahead_by": 1, "behind_by": 0, "total_commits": 1, "commits": [{"sha": "abcdef1234567", "commit": {"message": "Add feature", "author": {"name": "Contributor"}}, "author": None, "html_url": "https://github.com/owner/demo/commit/abcdef1234567"}]})
        if path == "/repos/owner/demo/collaborators":
            return httpx.Response(200, json=[{"login": "teammate", "role_name": "write", "permissions": {"push": True}, "html_url": "https://github.com/teammate"}])
        if path == "/repos/owner/demo/contributors":
            return httpx.Response(200, json=[{"login": "teammate", "contributions": 6, "html_url": "https://github.com/teammate"}])
        if path == "/repos/owner/demo/issues":
            return httpx.Response(200, json=[
                {"number": 8, "title": "Fix setup", "body": "document setup", "state": "open", "user": {"login": "tester"}, "labels": [], "updated_at": "2025-01-01T00:00:00Z", "html_url": "https://github.com/owner/demo/issues/8"},
                {"number": 9, "title": "Fix display", "body": "render issue", "state": "open", "user": {"login": "teammate"}, "labels": [], "updated_at": "2025-01-01T00:00:00Z", "html_url": "https://github.com/owner/demo/issues/9"},
                {"number": 10, "title": "Pull request", "body": "", "state": "open", "user": {"login": "tester"}, "labels": [], "updated_at": "2025-01-01T00:00:00Z", "html_url": "https://github.com/owner/demo/pull/10", "pull_request": {"url": "example"}},
            ])
        if path == "/repos/owner/demo/pulls/7":
            return httpx.Response(200, json={"number": 7, "title": "Example PR", "body": "description", "state": "open", "head": {"ref": "feature"}, "base": {"ref": "main"}, "user": {"login": "contributor"}, "mergeable": True})
        if path == "/repos/owner/demo/pulls/7/files":
            return httpx.Response(200, json=[{"filename": "src/app.py", "status": "modified", "additions": 2, "deletions": 1, "patch": "@@ -1 +1 @@"}])
        if path == "/repos/owner/demo/pulls/7/reviews":
            return httpx.Response(200, json=[{"user": {"login": "reviewer"}, "state": "APPROVED"}])
        if path == "/repos/owner/demo/issues/8" and request.method == "PATCH":
            self.assertEqual(json.loads(request.read()), {"state": "open", "title": "updated"})
            return httpx.Response(200, json={"number": 8, "state": "open", "html_url": "https://github.com/owner/demo/issues/8"})
        if path == "/repos/owner/demo/actions/runs/22/jobs":
            return httpx.Response(200, json={"jobs": [{"id": 1, "name": "test", "status": "completed", "conclusion": "success", "steps": []}]})
        if path == "/repos/owner/demo/releases/3" and request.method == "PATCH":
            return httpx.Response(200, json={"id": 3, "tag_name": "v1", "name": "release", "html_url": "https://github.com/owner/demo/releases/3"})
        if path == "/notifications":
            return httpx.Response(200, json=[{"id": "11", "unread": True, "reason": "review_requested", "subject": {"title": "Review this", "type": "PullRequest"}, "repository": {"full_name": "owner/demo"}}])
        if path == "/notifications/threads/11" and request.method == "PATCH":
            return httpx.Response(205)
        return httpx.Response(404, json={"message": f"Unexpected test route {request.method} {path}"})

    async def test_oauth_url_requests_expected_scopes_without_exposing_credentials(self) -> None:
        values = parse_qs(urlparse(self.integration.authorization_url("state-token")).query)
        self.assertEqual(values["state"], ["state-token"])
        self.assertIn("notifications", values["scope"][0])
        self.assertTrue(self.integration.account()["connected"])

    async def test_expired_access_token_is_refreshed_and_rotated(self) -> None:
        self.expired_access_token = True
        cipher = Fernet(self.key.encode())
        with self.integration._connection() as connection:
            connection.execute("UPDATE github_connection SET refresh_token=? WHERE id=1", (cipher.encrypt(b"test-refresh-token"),))

        repositories = await self.integration.repositories()

        self.assertEqual(repositories[0]["full_name"], "owner/demo")
        with self.integration._connection() as connection:
            row = connection.execute("SELECT token, refresh_token FROM github_connection WHERE id=1").fetchone()
        self.assertEqual(cipher.decrypt(row[0]), b"fresh-access-token")
        self.assertEqual(cipher.decrypt(row[1]), b"fresh-refresh-token")

    async def test_rest_views_updates_and_notifications_use_authenticated_api_client(self) -> None:
        repositories = await self.integration.repositories("demo")
        self.assertEqual(repositories[0]["full_name"], "owner/demo")

        commits = await self.integration.commits("owner/demo", "feature")
        self.assertEqual(commits[0]["short_sha"], "abcdef1")
        self.assertEqual(commits[0]["author"], "Contributor")
        comparison = await self.integration.compare_branches("owner/demo", "main", "feature")
        self.assertEqual(comparison["ahead_by"], 1)
        collaborators = await self.integration.collaborators("owner/demo")
        self.assertEqual(collaborators[0]["permission"], "write")
        insights = await self.integration.repository_insights("owner/demo")
        self.assertEqual(insights["stars"], 12)
        self.assertEqual(insights["contributors"], 1)

        pull = await self.integration.pull_request_details("owner/demo", 7)
        self.assertEqual(pull["files"][0]["path"], "src/app.py")
        self.assertEqual(pull["reviews"][0]["state"], "APPROVED")

        issue = await self.integration.update_issue("owner/demo", 8, "open", title="updated")
        self.assertEqual(issue["number"], 8)
        jobs = await self.integration.workflow_jobs("owner/demo", 22)
        self.assertEqual(jobs[0]["conclusion"], "success")
        release = await self.integration.update_release("owner/demo", 3, "v1", "release", "notes", False, False)
        self.assertEqual(release["id"], 3)
        notifications = await self.integration.notifications()
        self.assertTrue(notifications[0]["unread"])
        await self.integration.mark_notification_read("11")

    async def test_issue_search_filters_real_issue_fields_and_excludes_pull_requests(self) -> None:
        issues = await self.integration.issues("owner/demo", search="setup")
        self.assertEqual([issue["number"] for issue in issues], [8])


if __name__ == "__main__":
    unittest.main()
