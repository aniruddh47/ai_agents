"""Integration coverage for real, temporary local Git repositories."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.services.git_service import GitService, GitServiceError
from backend.services.workspace_service import WorkspaceService


class GitServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self._git("init", "-b", "main")
        self._git("config", "user.name", "Test User")
        self._git("config", "user.email", "test@example.com")
        (self.root / "README.md").write_text("base\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "initial commit")
        self.workspace_service = WorkspaceService()
        self.workspace_id, _ = self.workspace_service.open_workspace(str(self.root), trusted=True)
        self.service = GitService(self.workspace_service)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, check=check)

    async def test_status_stage_commit_graph_diff_and_tags(self) -> None:
        (self.root / "README.md").write_text("changed\n", encoding="utf-8")
        status = await self.service.status(self.workspace_id)
        self.assertEqual(status["branch"], "main")
        self.assertEqual(status["changes"][0]["path"], "README.md")
        contents = await self.service.diff_contents(self.workspace_id, "README.md")
        self.assertEqual(contents, {"original": "base\n", "modified": "changed\n"})

        with self.assertRaisesRegex(GitServiceError, "Stage at least one"):
            await self.service.commit(self.workspace_id, "missing stage")
        await self.service.stage(self.workspace_id, ["README.md"])
        await self.service.commit(self.workspace_id, "update readme")
        history = await self.service.history(self.workspace_id)
        self.assertEqual(history[0]["message"], "update readme")
        self.assertEqual(history[0]["author"], "Test User")
        self.assertTrue(history[0]["hash"])

        await self.service.create_tag(self.workspace_id, "v1.0", message="first release")
        self.assertEqual((await self.service.tags(self.workspace_id))[0]["name"], "v1.0")
        await self.service.delete_tag(self.workspace_id, "v1.0")
        self.assertEqual(await self.service.tags(self.workspace_id), [])

    async def test_branch_remote_configuration_and_safe_reset(self) -> None:
        await self.service.create_branch(self.workspace_id, "feature")
        branches = await self.service.branches(self.workspace_id)
        self.assertEqual(branches["current"], "feature")
        await self.service.rename_branch(self.workspace_id, "feature", "topic")
        self.assertEqual((await self.service.status(self.workspace_id))["branch"], "topic")
        with self.assertRaisesRegex(GitServiceError, "active branch"):
            await self.service.delete_branch(self.workspace_id, "topic")

        await self.service.set_remote(self.workspace_id, "origin", "https://github.com/example/repo.git")
        remotes = await self.service.remotes(self.workspace_id)
        self.assertEqual(remotes[0]["fetch_url"], "https://github.com/example/repo.git")
        with self.assertRaisesRegex(GitServiceError, "soft or mixed"):
            await self.service.reset(self.workspace_id, "HEAD", "hard")

    async def test_conflict_stages_and_explicit_resolution(self) -> None:
        self._git("branch", "incoming")
        (self.root / "README.md").write_text("current\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "current edit")
        self._git("switch", "incoming")
        (self.root / "README.md").write_text("incoming\n", encoding="utf-8")
        self._git("add", "README.md")
        self._git("commit", "-m", "incoming edit")
        incoming = self._git("rev-parse", "HEAD").stdout.strip()
        self._git("switch", "main")
        merge = self._git("merge", "incoming", check=False)
        self.assertNotEqual(merge.returncode, 0)

        status = await self.service.status(self.workspace_id)
        self.assertEqual(status["conflicts"][0]["path"], "README.md")
        stages = await self.service.conflict_stages(self.workspace_id, "README.md")
        self.assertEqual(stages["current"], "current\n")
        self.assertEqual(stages["incoming"], "incoming\n")
        self.assertTrue(incoming)
        await self.service.resolve_conflict(self.workspace_id, "README.md", "both")
        status = await self.service.status(self.workspace_id)
        self.assertEqual(status["conflicts"], [])
        self.assertIn("current", (self.root / "README.md").read_text(encoding="utf-8"))
        self.assertIn("incoming", (self.root / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
