"""Tests for biweekly extension release gating and release.yml wiring."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_release_due.py"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"

FIXTURE_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_DATE": "@1700000000 +0000",
    "GIT_COMMITTER_DATE": "@1700000000 +0000",
}


def git(root: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        text=True,
        capture_output=True,
        env=FIXTURE_ENV,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")


def commit_file(root: Path, rel_path: str, content: str, message: str) -> None:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(root, "add", rel_path)
    git(root, "commit", "-m", message)


class ReleaseDueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.email", "test@example.com")
        git(self.root, "config", "user.name", "Test")
        commit_file(
            self.root,
            "extensions/power-status-color/extension.js",
            "export default class {}\n",
            "feat: initial extension",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self, *args: str) -> dict[str, object]:
        result = subprocess.run(
            ["python3", str(SCRIPT), "--root", str(self.root), *args],
            text=True,
            capture_output=True,
            env=FIXTURE_ENV,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        return json.loads(result.stdout)

    def test_no_prior_tag_is_due(self):
        decision = self.run_check("--event", "schedule")
        self.assertTrue(decision["due"])
        self.assertIsNone(decision["last_tag"])

    def test_schedule_skips_within_biweekly_window(self):
        git(self.root, "tag", "26.12.0")
        commit_file(
            self.root,
            "extensions/power-status-color/extension.js",
            "export default class { enable() {} }\n",
            "fix: update extension",
        )
        decision = self.run_check(
            "--event",
            "schedule",
            "--min-days",
            "13",
            "--last-published-at",
            "2026-12-01T06:00:00Z",
            "--now",
            "2026-12-08T06:00:00Z",
        )
        self.assertFalse(decision["due"])
        self.assertEqual(decision["last_tag"], "26.12.0")
        self.assertIn("7.0 days ago", str(decision["reason"]))

    def test_schedule_skips_when_only_non_extension_files_changed(self):
        git(self.root, "tag", "26.12.0")
        commit_file(
            self.root,
            ".github/workflows/ci.yml",
            "name: ci\n",
            "ci: update workflow",
        )
        decision = self.run_check(
            "--event",
            "schedule",
            "--min-days",
            "13",
            "--last-published-at",
            "2026-12-01T06:00:00Z",
            "--now",
            "2026-12-15T06:00:00Z",
        )
        self.assertFalse(decision["due"])
        self.assertEqual(decision["last_tag"], "26.12.0")
        self.assertIn("no changes under extensions/", str(decision["reason"]))

    def test_schedule_releases_when_extensions_changed_and_cadence_elapsed(self):
        git(self.root, "tag", "26.12.0")
        commit_file(
            self.root,
            "extensions/power-status-color/extension.js",
            "export default class { enable() {} }\n",
            "fix: update extension",
        )
        decision = self.run_check(
            "--event",
            "schedule",
            "--min-days",
            "13",
            "--last-published-at",
            "2026-12-01T06:00:00Z",
            "--now",
            "2026-12-15T06:00:00Z",
        )
        self.assertTrue(decision["due"])
        self.assertEqual(decision["last_tag"], "26.12.0")

    def test_workflow_dispatch_bypasses_biweekly_window_when_extensions_changed(self):
        git(self.root, "tag", "26.12.0")
        commit_file(
            self.root,
            "extensions/power-status-color/extension.js",
            "export default class { enable() {} }\n",
            "fix: urgent fix",
        )
        decision = self.run_check(
            "--event",
            "workflow_dispatch",
            "--min-days",
            "13",
            "--last-published-at",
            "2026-12-13T06:00:00Z",
            "--now",
            "2026-12-15T06:00:00Z",
        )
        self.assertTrue(decision["due"])
        self.assertEqual(decision["last_tag"], "26.12.0")

    def test_workflow_dispatch_skips_without_extension_changes_unless_forced(self):
        git(self.root, "tag", "26.12.0")
        commit_file(
            self.root,
            "README.md",
            "# bluefin-bling\n",
            "docs: update readme",
        )
        unforced = self.run_check("--event", "workflow_dispatch")
        self.assertFalse(unforced["due"])

        forced = self.run_check("--event", "workflow_dispatch", "--force")
        self.assertTrue(forced["due"])
        self.assertEqual(forced["last_tag"], "26.12.0")

    def test_picks_highest_numeric_calendar_tag(self):
        git(self.root, "tag", "26.12.9")
        commit_file(
            self.root,
            "extensions/power-status-color/extension.js",
            "export default class { v = 10; }\n",
            "feat: release 10",
        )
        git(self.root, "tag", "26.12.10")
        commit_file(
            self.root,
            "README.md",
            "# docs only\n",
            "docs: after 26.12.10",
        )
        decision = self.run_check(
            "--event",
            "schedule",
            "--min-days",
            "13",
            "--last-published-at",
            "2026-12-01T06:00:00Z",
            "--now",
            "2026-12-15T06:00:00Z",
        )
        self.assertFalse(decision["due"])
        self.assertEqual(decision["last_tag"], "26.12.10")

    def test_release_workflow_wires_schedule_and_gate(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        for needle in (
            "schedule:",
            "workflow_dispatch:",
            "push:",
            "check_release_due.py",
            "pack_extensions.py",
        ):
            self.assertIn(needle, text)
        self.assertIsNone(re.search(r"run:[\s\S]*\$\{\{\s*inputs\.", text))


if __name__ == "__main__":
    unittest.main()
