#!/usr/bin/env python3
"""Build the archives published with each calendar-versioned release.

Every extension is discovered from ``extensions/`` at call time, so a new
folder is packaged without editing a list. Each archive contains that
extension's tracked files at the archive root, which is the layout
``gnome-extensions install`` and downstream image builds expect. A
``SHA256SUMS`` file is written beside the archives so consumers can pin and
verify the exact bytes they download.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EXTENSIONS_DIRNAME = "extensions"


def git(
    root: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        text=True,
        capture_output=True,
        check=check,
        env={**os.environ, **env} if env else None,
    )


def extension_dirs(root: Path) -> list[Path]:
    """Return every extension folder, sorted by name."""
    base = root / EXTENSIONS_DIRNAME
    if not base.is_dir():
        return []
    return sorted(path for path in base.iterdir() if path.is_dir())


def commit_epoch(root: Path, ref: str) -> int:
    """Return the Unix timestamp of the commit ``ref`` resolves to."""
    result = git(root, "log", "-1", "--format=%ct", ref, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        raise SystemExit(f"cannot read commit time for {ref}: {result.stderr.strip()}")
    return int(result.stdout.strip())


def build_archive(
    root: Path, ref: str, name: str, output: Path, epoch: int
) -> tuple[Path, str]:
    """Archive one extension at ``ref`` and return its path and SHA-256."""
    archive = output / f"{name}.zip"
    if archive.exists():
        archive.unlink()

    source = f"{ref}:{EXTENSIONS_DIRNAME}/{name}"
    # A tree ID (the form below) would otherwise stamp every entry with the
    # build time. Pin the archive to the commit instead, in UTC, so rebuilding
    # a tag on another runner reproduces the same bytes.
    result = git(
        root,
        "archive",
        "--format=zip",
        f"--mtime=@{epoch}",
        f"--output={archive.resolve()}",
        source,
        check=False,
        env={"TZ": "UTC"},
    )
    if result.returncode != 0:
        raise SystemExit(f"git archive failed for {source}: {result.stderr.strip()}")

    try:
        with zipfile.ZipFile(archive) as zip_file:
            members = zip_file.namelist()
    except zipfile.BadZipFile as error:
        raise SystemExit(f"git archive produced an invalid zip for {name}: {error}")
    if "metadata.json" not in members:
        raise SystemExit(
            f"{name}.zip has no metadata.json at its root; the archive must be "
            "installable with `gnome-extensions install`"
        )

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    return archive, digest


def pack(root: Path, ref: str, output: Path) -> list[dict[str, str]]:
    """Archive every extension and write ``SHA256SUMS``."""
    output.mkdir(parents=True, exist_ok=True)
    directories = extension_dirs(root)
    if not directories:
        raise SystemExit(f"no extensions found under {root / EXTENSIONS_DIRNAME}")

    epoch = commit_epoch(root, ref)
    packed = []
    for directory in directories:
        name = directory.name
        archive, digest = build_archive(root, ref, name, output, epoch)
        packed.append({"extension": name, "archive": archive.name, "sha256": digest})

    (output / "SHA256SUMS").write_text(
        "".join(f"{item['sha256']}  {item['archive']}\n" for item in packed),
        encoding="utf-8",
    )
    return packed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--ref", default="HEAD", help="git tree to package (default: HEAD)")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    packed = pack(args.root.resolve(), args.ref, args.output.resolve())
    print(json.dumps({"ref": args.ref, "extensions": packed}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
