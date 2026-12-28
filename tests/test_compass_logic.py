"""Behaviour of the pure modules behind the Compass extensions.

The engine-specific code cannot run in this repo, but the parsers, command
builders and provider resolution are plain modules. These tests execute the
shipped source through `tests/compass_logic.mjs` so the review fixes are
proved by behaviour rather than by reading source text.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from extension_manifest import REPO_ROOT

NODE = shutil.which("node")
HARNESS = REPO_ROOT / "tests" / "compass_logic.mjs"


def run_scenario(name: str) -> object:
    env = dict(os.environ, NODE_NO_WARNINGS="1")
    result = subprocess.run(
        [NODE, str(HARNESS), name],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError(f"harness {name} failed: {result.stderr}")
    return json.loads(result.stdout)


@unittest.skipIf(NODE is None, "node is not installed")
class TestCompassLogic(unittest.TestCase):
    def test_distrobox_rows_are_parsed_with_hex_ids_and_status_before_image(self):
        containers = run_scenario("distrobox")
        self.assertEqual(len(containers), 2)
        self.assertEqual(containers[0]["id"], "3f2a1b9c7d8e")
        self.assertEqual(containers[0]["name"], "fedora-box")
        self.assertEqual(containers[0]["status"], "Up 2 hours")
        self.assertEqual(
            containers[0]["image"], "quay.io/fedora/fedora-toolbox:41"
        )
        self.assertEqual(containers[0]["state"], "running")
        self.assertEqual(containers[1]["state"], "exited")
        for container in containers:
            self.assertEqual(container["runtime"], "distrobox")

    def test_engine_discovery_parses_tagged_sections_and_builds_a_host_script(self):
        result = run_scenario("discovery-output")
        names = [(c["runtime"], c["name"]) for c in result["containers"]]
        self.assertEqual(
            names, [("distrobox", "fedora-box"), ("podman", "web")]
        )
        script = result["script"]
        self.assertIn("command -v podman", script)
        self.assertIn("podman ps --filter status=running", script)
        self.assertIn("command -v distrobox", script)
        self.assertIn("distrobox list --no-color", script)

    def test_including_stopped_containers_asks_the_runtimes_for_all(self):
        script = run_scenario("discovery-output")["stoppedScript"]
        self.assertIn("podman ps --all --format", script)
        self.assertIn("docker ps --all --format", script)
        self.assertNotIn("status=running", script)

    def test_stopped_container_command_is_one_argument_to_the_terminal(self):
        result = run_scenario("stopped-container")
        command = result["command"]
        self.assertTrue(command.startswith("/bin/sh -c '"))
        self.assertIn("podman", command)
        self.assertIn("exec", command)
        self.assertIn("abc123", command)
        # The && must be inside the single-quoted argument, not an outer split.
        self.assertEqual(command.count("&&"), 1)
        self.assertTrue(command.index("'") < command.index("&&") < command.rindex("'"))
        self.assertIn("ghostty -e " + command, result["rendered"])

    def test_cask_only_search_still_returns_the_cask(self):
        result = run_scenario("brew-cask-only")
        self.assertEqual(len(result["index"]["formulae"]), 1)
        self.assertEqual(len(result["index"]["casks"]), 1)
        self.assertEqual(result["results"], [
            {
                "name": "firefox",
                "kind": "cask",
                "description": "Web browser",
            }
        ])

    def test_search_finds_formulae_and_casks_and_honours_the_toggles(self):
        result = run_scenario("brew-search-mixed")
        kinds = [(r["name"], r["kind"]) for r in result["both"]]
        self.assertEqual(kinds, [("ripgrep", "formula"), ("grep-gui", "cask")])
        self.assertEqual([r["kind"] for r in result["formulaeOnly"]], ["formula"])
        self.assertEqual([r["kind"] for r in result["casksOnly"]], ["cask"])
        self.assertEqual(result["empty"], [])
        self.assertEqual(result["capped"], 60)

    def test_name_matches_survive_the_cap_ahead_of_description_matches(self):
        result = run_scenario("brew-search-ranking")
        self.assertEqual(len(result), 60)
        self.assertEqual(
            [(r["name"], r["kind"]) for r in result[:5]],
            [
                ("git", "formula"),
                ("git", "cask"),
                ("digit", "formula"),
                ("git-gui", "cask"),
                ("a0", "formula"),
            ],
        )

    def test_overlapping_searches_share_one_index_download(self):
        result = run_scenario("brew-index-overlap")
        self.assertEqual(result["startedWhileLoading"], 1)
        # A failed download reaches every waiting search and is not kept.
        self.assertEqual(result["failed"], ["rejected", "rejected"])
        self.assertEqual(result["retried"], "index")
        self.assertEqual(result["started"], 2)

    def test_index_loader_joins_a_running_download(self):
        # index.ts imports the engine API, so the harness cannot load it.
        source = (
            REPO_ROOT / "compass-extensions" / "brew-search" / "src" / "index.ts"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "export const loadPackageIndex = shareInFlight(", source
        )

    def test_install_and_page_links_distinguish_casks_from_formulae(self):
        result = run_scenario("brew-search-mixed")
        self.assertEqual(result["formulaInstall"], ["install", "ripgrep"])
        self.assertEqual(result["caskInstall"], ["install", "--cask", "firefox"])
        self.assertEqual(
            result["formulaUrl"], "https://formulae.brew.sh/formula/ripgrep"
        )
        self.assertEqual(result["caskUrl"], "https://formulae.brew.sh/cask/firefox")

    def test_running_container_opens_a_shell_with_a_single_exec(self):
        result = run_scenario("container-open-terminal")
        self.assertEqual(result["podman"], "'podman' exec -it 'abc123' '/bin/bash'")
        # A blank shell preference falls back to /bin/sh.
        self.assertEqual(result["docker"], "'docker' exec -it 'abc123' '/bin/sh'")
        self.assertEqual(result["distrobox"], "distrobox enter 'fedora-box'")
        self.assertNotIn("&&", result["podman"])

    def test_container_ids_cannot_break_out_of_the_shell_quoting(self):
        result = run_scenario("container-open-terminal")
        self.assertIn("'a'\\''b'", result["quoted"])

    def test_terminal_templates_resolve_and_expand(self):
        result = run_scenario("container-open-terminal")
        self.assertEqual(result["defaultTemplate"], "ghostty -e {command}")
        self.assertEqual(result["customTemplate"], "kitty {command}")
        self.assertEqual(
            result["appended"], "xterm -e podman exec -it abc123 /bin/sh"
        )

    def run_launch_script(self, script, installed):
        """Run a wrapper with only `installed` on PATH; return (result, argv)."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "argv"
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (bin_dir / "rm").symlink_to(shutil.which("rm"))
            record = f"printf '%s\\n' \"${{0##*/}}\" \"$@\" > '{log}'"
            stubs = {name: record for name in installed}
            stubs["setsid"] = 'shift\n"$@"'
            if "flatpak" in stubs:
                stubs["flatpak"] = f'[ "$1" = info ] || {record}'
            for name, body in stubs.items():
                stub = bin_dir / name
                stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
                stub.chmod(0o755)
            wrapper = root / "open.sh"
            wrapper.write_text(script, encoding="utf-8")
            result = subprocess.run(
                ["/bin/sh", str(wrapper)],
                env={"PATH": str(bin_dir)},
                input="\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertFalse(wrapper.exists(), "the wrapper must delete itself")
            argv = log.read_text(encoding="utf-8").splitlines() if log.exists() else None
            return result, argv

    def test_installed_terminal_is_launched_with_the_container_command(self):
        scripts = run_scenario("launch-script")
        command = ["podman", "exec", "-it", "a b", "/bin/sh"]
        result, argv = self.run_launch_script(scripts["kitty"], ["kitty"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(argv, ["kitty", *command])
        _, argv = self.run_launch_script(scripts["ghostty"], ["ghostty", "flatpak"])
        self.assertEqual(argv, ["ghostty", "-e", *command])

    def test_ghostty_falls_back_to_the_flatpak(self):
        script = run_scenario("launch-script")["ghostty"]
        result, argv = self.run_launch_script(script, ["flatpak"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            argv,
            ["flatpak", "run", "com.mitchellh.ghostty", "-e",
             "podman", "exec", "-it", "a b", "/bin/sh"],
        )

    def test_missing_terminal_is_reported_instead_of_ignored(self):
        scripts = run_scenario("launch-script")
        for name in ("ghostty", "kitty"):
            with self.subTest(terminal=name):
                result, argv = self.run_launch_script(scripts[name], [])
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"{name} is not installed", result.stdout)
                self.assertIsNone(argv)

    def test_quoted_custom_terminal_is_not_checked(self):
        script = run_scenario("launch-script")["quoted"]
        self.assertNotIn("command -v", script)
        self.assertIn("setsid -f '/opt/my term/run' 'podman'", script)

    def test_terminal_launcher_writes_the_checked_wrapper(self):
        # terminal.ts imports the engine API, so the harness cannot load it.
        source = (
            REPO_ROOT / "compass-extensions" / "container-terminal" / "src"
            / "terminal.ts"
        ).read_text(encoding="utf-8")
        self.assertIn("writeFile(scriptPath, launchScript(full)", source)


if __name__ == "__main__":
    unittest.main()
