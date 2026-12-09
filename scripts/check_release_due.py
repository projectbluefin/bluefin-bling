#!/usr/bin/env python3
"""Decide whether a scheduled or manual bluefin-bling release is due.

Checks the highest calendar release tag (YY.MM.N), enforces a minimum cadence
for scheduled runs, and verifies that tracked files under ``extensions/``
changed since that tag unless ``--force`` is passed.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
TAG_RE = re.compile(r"^([0-9]{2})\.([0-9]{2})\.([0-9]+)$")


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def highest_calendar_tag(root: Path) -> str | None:
    """Return the highest YY.MM.N tag by numeric tuple, or None."""
    tags: list[tuple[tuple[int, int, int], str]] = []
    for line in git(root, "tag", "--list").splitlines():
        tag = line.strip()
        match = TAG_RE.match(tag)
        if match:
            key = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
            tags.append((key, tag))
    if not tags:
        return None
    return max(tags, key=lambda item: item[0])[1]


def parse_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into an aware UTC datetime."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def tag_commit_time(root: Path, tag: str) -> datetime:
    """Return the UTC commit timestamp for ``tag``."""
    raw = git(root, "log", "-1", "--format=%ct", tag).strip()
    if not raw:
        raise SystemExit(f"cannot read commit time for tag {tag}")
    return datetime.fromtimestamp(int(raw), tz=timezone.utc)


def check_release_due(
    root: Path,
    event: str,
    min_days: int,
    last_published_at: str = "",
    now: str = "",
    force: bool = False,
) -> dict[str, object]:
    """Return a JSON-serializable release decision dict."""
    last_tag = highest_calendar_tag(root)
    if last_tag is None:
        return {
            "due": True,
            "reason": "no previous calendar release tag",
            "last_tag": None,
        }

    if event == "schedule":
        now_dt = parse_timestamp(now) if now else datetime.now(timezone.utc)
        published_dt = (
            parse_timestamp(last_published_at)
            if last_published_at.strip()
            else tag_commit_time(root, last_tag)
        )
        elapsed_days = (now_dt - published_dt).total_seconds() / 86400.0
        if elapsed_days < min_days:
            return {
                "due": False,
                "reason": (
                    f"last release {last_tag} was {elapsed_days:.1f} days ago "
                    f"(minimum {min_days})"
                ),
                "last_tag": last_tag,
            }

    if not force:
        changed = [
            line.strip()
            for line in git(
                root, "diff", "--name-only", f"{last_tag}..HEAD", "--", "extensions/"
            ).splitlines()
            if line.strip()
        ]
        if not changed:
            return {
                "due": False,
                "reason": f"no changes under extensions/ since {last_tag}",
                "last_tag": last_tag,
            }
        return {
            "due": True,
            "reason": (
                f"{len(changed)} file(s) changed under extensions/ since {last_tag}"
            ),
            "last_tag": last_tag,
        }

    return {
        "due": True,
        "reason": f"forced release since {last_tag}",
        "last_tag": last_tag,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--event",
        choices=("schedule", "workflow_dispatch"),
        required=True,
    )
    parser.add_argument("--min-days", type=int, default=13)
    parser.add_argument("--last-published-at", default="")
    parser.add_argument("--now", default="")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)

    decision = check_release_due(
        root=args.root.resolve(),
        event=args.event,
        min_days=args.min_days,
        last_published_at=args.last_published_at,
        now=args.now,
        force=args.force,
    )
    print(json.dumps(decision))
    return 0


if __name__ == "__main__":
    sys.exit(main())
