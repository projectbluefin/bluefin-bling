"""Behaviour tests for the release archive builder."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "pack_extensions.py"

# Isolate the fixture from host git configuration and commit hooks, and pin the
# commit time so the expected archive timestamp is a constant.
FIXED_EPOCH = 1_700_000_000
FIXTURE_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_DATE": f"@{FIXED_EPOCH} +0000",
    "GIT_COMMITTER_DATE": f"@{FIXED_EPOCH} +0000",
}


def git(root: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        env=FIXTURE_ENV,
    )
    if result.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {result.stderr}")


class PackExtensionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.output = self.root / "dist"
        (self.root / "extensions" / "alpha" / "schemas").mkdir(parents=True)
        (self.root / "extensions" / "beta").mkdir(parents=True)

        for name in ("alpha", "beta"):
            directory = self.root / "extensions" / name
            (directory / "metadata.json").write_text(
                json.dumps({"uuid": f"{name}@projectbluefin.io", "version": 1}),
                encoding="utf-8",
            )
            (directory / "extension.js").write_text("export default class {};\n", encoding="utf-8")
        (self.root / "extensions" / "alpha" / "schemas" / "test.gschema.xml").write_text(
            "<schemalist/>\n", encoding="utf-8"
        )

        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.email", "test@example.com")
        git(self.root, "config", "user.name", "Test")
        git(self.root, "add", ".")
        git(self.root, "commit", "-m", "test: create fixture extensions")

        # Untracked files are packaging residue and must never enter a release.
        (self.root / "extensions" / "alpha" / "local.zip").write_text("junk", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def pack(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--root",
                str(self.root),
                "--output",
                str(self.output),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_packages_every_discovered_extension_at_the_archive_root(self):
        result = self.pack()
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        self.assertEqual(
            sorted(path.name for path in self.output.glob("*.zip")),
            ["alpha.zip", "beta.zip"],
        )
        with zipfile.ZipFile(self.output / "alpha.zip") as archive:
            members = archive.namelist()
        self.assertIn("metadata.json", members)
        self.assertIn("schemas/test.gschema.xml", members)
        self.assertNotIn("local.zip", members)

    def test_sha256sums_match_the_published_archives(self):
        result = self.pack()
        self.assertEqual(result.returncode, 0, msg=result.stderr)

        for line in (self.output / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, filename = line.split("  ", 1)
            self.assertEqual(
                digest,
                hashlib.sha256((self.output / filename).read_bytes()).hexdigest(),
            )

    def test_archives_are_reproducible(self):
        # Zip timestamps have two-second granularity; FIXED_EPOCH is even.
        expected = time.gmtime(FIXED_EPOCH)[:6]

        first = self.pack()
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        first_digests = (self.output / "SHA256SUMS").read_text(encoding="utf-8")
        with zipfile.ZipFile(self.output / "alpha.zip") as archive:
            self.assertEqual(
                {entry.date_time for entry in archive.infolist()},
                {expected},
            )

        second = self.pack()
        self.assertEqual(second.returncode, 0, msg=second.stderr)
        self.assertEqual(
            first_digests,
            (self.output / "SHA256SUMS").read_text(encoding="utf-8"),
        )

    def test_reports_the_published_bytes(self):
        result = self.pack()
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(
            sorted(item["archive"] for item in report["extensions"]),
            ["alpha.zip", "beta.zip"],
        )


if __name__ == "__main__":
    unittest.main()
