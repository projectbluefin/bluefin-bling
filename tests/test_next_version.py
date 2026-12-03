"""Tests for the YY.MM.N release tag sequence."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "next-version.sh"

# Isolate the fixture from host git configuration and hooks, and pin commit
# dates so the throwaway repository is reproducible everywhere.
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


class NextVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.email", "test@example.com")
        git(self.root, "config", "user.name", "Test")
        git(self.root, "commit", "--allow-empty", "-m", "test: fixture")

    def tearDown(self):
        self.tmp.cleanup()

    def next_version(self, slot: str) -> subprocess.CompletedProcess[str]:
        env = {**FIXTURE_ENV, "NEXT_VERSION_SLOT": slot}
        return subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=self.root,
            text=True,
            capture_output=True,
            env=env,
        )

    def test_first_release_in_a_month_is_zero(self):
        result = self.next_version("26.12")
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "26.12.0")

    def test_increments_within_the_calendar_slot_only(self):
        for tag in ("26.11.9", "26.12.0", "26.12.3", "26.12.10"):
            git(self.root, "tag", tag)

        result = self.next_version("26.12")
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        self.assertEqual(result.stdout.strip(), "26.12.11")

    def test_rejects_a_malformed_slot(self):
        result = self.next_version("26-12")
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid slot", result.stderr)

    def test_rejects_arguments(self):
        result = subprocess.run(
            ["bash", str(SCRIPT), "extra"],
            cwd=self.root,
            text=True,
            capture_output=True,
            env=FIXTURE_ENV,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("no arguments", result.stderr)


if __name__ == "__main__":
    unittest.main()
