---
name: release-and-publishing
version: "1.0"
last_updated: "2026-12-27"
one_line_purpose: Cut calendar-versioned extension releases and pin them from images.
entry_point: docs/skills/release-and-publishing.md
category: ci-ops
mcp_compliance_level: partial
optimization_status: draft
status: active
dependencies: []
tags: [release, publishing, versioning, calver, pins]
description: >-
  How bluefin-bling publishes extension archives. Tags use the factory calendar
  scheme YY.MM.N; a tag push runs the release workflow, which gates on a green
  ci run and publishes each extension as a zip with SHA256SUMS. Use when cutting
  a release, verifying a published asset, or pinning an extension in an image.
metadata:
  type: runbook
---

# Release and Publishing

## When to Use

- Cutting a release after work on `main` is green.
- Pinning a published extension from an image, Containerfile, or build script.
- Diagnosing a tag push that did not publish, or an image that downloaded the
  wrong bytes.

## Version scheme

Releases use the factory calendar tag `YY.MM.N`:

- `YY` — two-digit year, `MM` — zero-padded month.
- `N` — release sequence within that month.

The first release was `26.12.0`; `scripts/next-version.sh` prints the next
tag, starting each month at `.0`. There are no per-extension versions and no
prerelease mode. `metadata.json`'s integer `version` remains the value GNOME
Shell and extensions.gnome.org compare; the git tag is what downstream images
pin.

## Cutting a release

[`.github/workflows/release.yml`](../../.github/workflows/release.yml) handles
both scheduled biweekly releases and manual releases:

- **Scheduled (biweekly)**: Runs Wednesdays at `06:00 UTC`. `scripts/check_release_due.py`
  skips the run unless at least 13 days have elapsed since the latest release
  and tracked files under `extensions/` have changed since the highest
  `YY.MM.N` tag. Non-extension commits (CI, docs, compass, tests) never
  trigger a scheduled release. It also skips if `main` `HEAD` does not have a
  successful `ci` run.
- **Urgent / manual (`workflow_dispatch`)**: Bypasses the biweekly wait; still
  requires changes under `extensions/` since the highest `YY.MM.N` tag and a
  successful `ci` run on `main` `HEAD`.
- **Direct tag push**: Release a specific commit that is already on `main` and
  green:

```bash
git fetch origin main
git checkout main
git pull --ff-only
gh run list --workflow ci.yml --commit "$(git rev-parse HEAD)" --limit 1
tag="$(./scripts/next-version.sh)"
git tag -a "$tag" -m "$tag"
git push origin "$tag"
```

When a release is due or tagged, the workflow:

1. Rejects tags that are not `YY.MM.N` (on tag push) or computes the next
   `YY.MM.N` tag with `scripts/next-version.sh`.
2. Requires a successful `ci` run for the exact target commit on `main`.
3. Runs `scripts/pack_extensions.py`, which discovers every folder under
   `extensions/` and archives its tracked files at that commit with
   `git archive`. Contents sit at the archive root, so
   `gnome-extensions install --force <extension>.zip` works directly.
4. Writes `SHA256SUMS` and publishes a non-draft, latest GitHub release with
   `--generate-notes`.

Never retag or replace an asset on a published release. A wrong release is
superseded by the next `YY.MM.N` tag; consumers that pinned the old tag keep
the exact bytes they verified.

## When a scheduled release fails

`.github/workflows/ci-alert.yml` opens (or reopens) an issue titled
`[CI] Release failed on main` when a scheduled run fails. Close it by hand once
a release has published: a later green run does not close it, because a run with
nothing due also succeeds. Failed tag pushes and manual (`workflow_dispatch`)
runs raise no alert, so watch those runs yourself.

## Published assets

Each release carries one archive per extension plus the checksum file:

| Asset | Contents |
|---|---|
| `light-style.zip` | `extensions/light-style/` tracked files at the tag |
| `power-status-color.zip` | `extensions/power-status-color/` tracked files at the tag |
| `syncthing-toggle.zip` | `extensions/syncthing-toggle/` tracked files at the tag |
| `SHA256SUMS` | one `sha256  <extension>.zip` line per archive |

Archives are reproducible for a tag: every entry is stamped with the tagged
commit's UTC time (`git archive --mtime=@<commit>`; zip timestamps have
two-second granularity), not the build time, so rebuilding the same tag yields
the same digest.

## Pinning from an image

Pin the tag and verify the digest in the same build step:

```bash
release=26.12.0
base="https://github.com/projectbluefin/bluefin-bling/releases/download/${release}"
curl -fsSLO "$base/syncthing-toggle.zip"
curl -fsSLO "$base/SHA256SUMS"
sha256sum --check SHA256SUMS
```

Extract into the UUID the archive's `metadata.json` declares, for example
`/usr/share/gnome-shell/extensions/syncthing-toggle@projectbluefin.io/`, and run
`glib-compile-schemas` on any bundled `schemas/` directory.

Renovate can track these tags with the `github-releases` datasource:

```json
{
  "datasourceTemplate": "github-releases",
  "depNameTemplate": "projectbluefin/bluefin-bling",
  "extractVersionTemplate": "^(?<version>\\d{2}\\.\\d{2}\\.\\d+)$",
  "versioningTemplate": "loose"
}
```

Never pin a branch or `main`: those move without a verifiable archive digest.

## Verification

```bash
R=projectbluefin/bluefin-bling
gh release view 26.12.0 --repo "$R"
gh release download 26.12.0 --repo "$R" --dir /tmp/bling-release
cd /tmp/bling-release && sha256sum --check SHA256SUMS
unzip -l syncthing-toggle.zip | head
```

## Red Flags

- Tagging a branch commit, an unmerged PR, or a commit whose `ci` run is red.
- Re-pushing a tag or deleting a release asset to "fix" a published version.
- Downloading `main` because the release tag was inconvenient.
- Verifying only the tag, not `SHA256SUMS`.
