"""Exercise the shipped GJS deployment helper in isolated XDG homes."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "extensions" / "syncthing-toggle" / "service.js"
GJS = shutil.which("gjs")
VENDOR_DROP_IN = "/usr/lib/systemd/user/service.d/10-timeout-abort.conf"
GENERATOR = next((path for path in (
    shutil.which("podman-system-generator"),
    "/usr/lib/systemd/system-generators/podman-system-generator",
    "/usr/libexec/podman/quadlet",
) if path and Path(path).is_file()), None)


def systemd_arguments(command):
    """Decode systemd quoting/C escapes, keeping literal Unicode as UTF-8."""
    arguments, word = [], bytearray()
    quote = None
    index = 0
    escapes = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "s": 32}
    while index < len(command):
        char = command[index]
        if char == "\\":
            index += 1
            escaped = command[index]
            if escaped in ("x", "u", "U"):
                count = {"x": 2, "u": 4, "U": 8}[escaped]
                digits = command[index + 1:index + 1 + count]
                if len(digits) != count or not re.fullmatch(r"[0-9a-fA-F]+", digits):
                    raise ValueError("Invalid systemd hexadecimal escape")
                value = int(digits, 16)
                word.extend(bytes([value]) if escaped == "x" else chr(value).encode("utf-8"))
                index += count
            elif escaped in escapes:
                word.append(escapes[escaped])
            elif escaped in ("\\", '"', "'"):
                word.extend(escaped.encode("utf-8"))
            else:
                raise ValueError("Unexpected systemd argument escape")
        elif char in ('"', "'") and quote in (None, char):
            quote = char if quote is None else None
        elif char.isspace() and quote is None:
            if word:
                arguments.append(word.decode("utf-8").replace("%%", "%"))
                word.clear()
        else:
            word.extend(char.encode("utf-8"))
        index += 1
    if quote is not None:
        raise ValueError("Unclosed systemd argument quote")
    if word:
        arguments.append(word.decode("utf-8").replace("%%", "%"))
    return arguments


@unittest.skipUnless(GJS, "real GJS is required")
class SyncthingServiceBehavior(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name) / "home"
        self.home.mkdir(mode=0o700)
        self.config = self.home / "config % café"
        self.state = self.home / "state % café"
        self.config.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self.runtime_dir = Path(self.temporary.name) / "runtime"
        self.runtime_dir.mkdir(mode=0o700)
        self.host_env = os.environ.copy()
        self.env = {
            **self.host_env,
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.config),
            "XDG_STATE_HOME": str(self.state),
            "XDG_DATA_HOME": str(self.home / "data"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "XDG_RUNTIME_DIR": str(self.runtime_dir),
        }
        self.env.pop("DBUS_SESSION_BUS_ADDRESS", None)
        self.state_dir = self.state / "syncthing"
        self.quadlet_dir = self.config / "containers" / "systemd"
        self.quadlet = self.quadlet_dir / "syncthing.container"
        self.set_directories({})

    def set_directories(self, paths):
        kinds = ("DOCUMENTS", "MUSIC", "PICTURES", "VIDEOS", "TEMPLATES")
        lines = []
        for kind in kinds:
            value = str(paths.get(kind, self.home)).replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'XDG_{kind}_DIR="{value}"')
        (self.config / "user-dirs.dirs").write_text("\n".join(lines) + "\n")

    def invoke(self, action="prepare", expected_success=True, env=None, helper=HELPER,
               expected_error=None, **kwargs):
        request = {"action": action, "port": 18384, "serviceName": "syncthing.service", **kwargs}
        argv = [GJS, "-m", str(HELPER), json.dumps(request)]
        if helper != HELPER:
            argv = [GJS, "-m", str(helper), json.dumps(request)]
        result = subprocess.run(
            argv,
            env=self.env if env is None else env, capture_output=True, text=True, timeout=30,
        )
        if expected_success:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0)
        if expected_error is None:
            self.assertEqual(result.stdout, "")
        else:
            self.assertEqual(json.loads(result.stdout), {"error": expected_error})
        return result

    def metadata(self):
        return json.loads((self.state_dir / "desktop.json").read_text())

    def seam_helper(self, scenario, native_active=False):
        """Keep real GJS/I/O/timeout; fake only Podman and native observation."""
        fixture = Path(self.temporary.name) / "helper-seams"
        fixture.mkdir(exist_ok=True)
        scenario_file = fixture / "scenario.json"
        scenario_file.write_text(json.dumps(scenario))
        events = fixture / "events.jsonl"
        events.write_text("")
        podman = fixture / "podman"
        podman.write_text("#!/usr/bin/python3\n" + textwrap.dedent(f"""\
            import json
            import pathlib
            import sys

            fixture = pathlib.Path({str(fixture)!r})
            scenario = json.loads((fixture / "scenario.json").read_text())
            args = sys.argv[1:]
            with (fixture / "events.jsonl").open("a") as log:
                log.write(json.dumps(args) + "\\n")
            action = args[0]
            status = scenario.get(action + "_status", 0)
            if status:
                print("private daemon body, key=do-not-disclose", file=sys.stderr)
                sys.exit(status)
            if action == "run":
                print(scenario.get("raw_response", json.dumps(scenario.get("response", {{"folders": []}}))))
            elif action != "rm":
                sys.exit(125)
            """))
        podman.chmod(0o700)
        source = HELPER.read_text()
        # Native identity is a separate seam; never consult or mutate the host unit.
        source = source.replace("function legacyRunning(", "function hostLegacyRunning(")
        source = source.replace("function knownNativeUnit(", "function hostKnownNativeUnit(")
        source += (f"\nfunction legacyRunning() {{ return {json.dumps(native_active)}; }}\n"
                   "function knownNativeUnit() { return true; }\n")
        source = source.replace("'/usr/bin/podman'", json.dumps(str(podman)))
        helper = fixture / "service.js"
        helper.write_text(source)
        shutil.copyfile(HELPER.parent / "syncthing.container.in", fixture / "syncthing.container.in")
        return helper, scenario_file, events

    def seed_native_state(self):
        self.state_dir.mkdir(mode=0o700)
        original = b"private native state; preserve identity and credentials exactly\n"
        (self.state_dir / "config.xml").write_bytes(original)
        wants = self.config / "systemd" / "user" / "default.target.wants"
        wants.mkdir(parents=True, mode=0o700)
        link = wants / "syncthing.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        return original, link

    def assert_native_state_untouched(self, original, link):
        self.assertEqual((self.state_dir / "config.xml").read_bytes(), original)
        self.assertEqual(str(link.readlink()), "/usr/lib/systemd/user/syncthing.service")
        self.assertFalse((self.state_dir / "container.env").exists())
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertFalse(self.quadlet.exists())

    def test_stopped_native_handshake_does_not_acquire_or_inspect_image(self):
        original, link = self.seed_native_state()
        helper, _, events = self.seam_helper({"run_status": 125})
        response = self.invoke(helper=helper)
        self.assertTrue(response["nativeStartRequired"])
        self.assertTrue(response["restartRequired"])
        self.assertEqual(events.read_text(), "")
        self.assert_native_state_untouched(original, link)

    def test_stopped_native_accepts_only_the_vendor_drop_in(self):
        # Real unit checks against a fake systemctl; a root-owned system file
        # stands in for the packaged unit and the vendor drop-in.
        original, link = self.seed_native_state()
        fixture = Path(self.temporary.name) / "native-unit"
        fixture.mkdir()
        shutil.copyfile(HELPER.parent / "syncthing.container.in", fixture / "syncthing.container.in")
        system_file = "/usr/lib/os-release"
        user_file = fixture / "user-owned.conf"
        user_file.write_text("[Service]\n")
        systemctl = fixture / "systemctl"
        helper = fixture / "service.js"
        refused = "restore the packaged syncthing.service"
        for name, vendor, drop_ins, accepted in (
            ("no drop-in", system_file, "", True),
            ("vendor drop-in", system_file, system_file, True),
            ("other drop-in", system_file, "/usr/lib/systemd/user/syncthing.service.d/x.conf", False),
            ("vendor and other", system_file, f"{system_file} {user_file}", False),
            ("vendor path not root-owned", str(user_file), str(user_file), False),
        ):
            with self.subTest(name):
                systemctl.write_text(
                    "#!/bin/sh\ncat <<'EOF'\nLoadState=loaded\nActiveState=inactive\nMainPID=0\n"
                    f"FragmentPath={system_file}\nDropInPaths={drop_ins}\nEOF\n")
                systemctl.chmod(0o700)
                source = HELPER.read_text()
                for old, new in (
                    ("'/usr/bin/systemctl'", str(systemctl)),
                    ("'/usr/lib/systemd/user/syncthing.service'", system_file),
                    (f"'{VENDOR_DROP_IN}'", vendor),
                ):
                    self.assertIn(old, source)
                    source = source.replace(old, json.dumps(new))
                helper.write_text(source)
                result = self.invoke(helper=helper, expected_success=accepted)
                if accepted:
                    self.assertTrue(result["nativeStartRequired"])
                else:
                    self.assertIn(refused, result.stderr)
                self.assert_native_state_untouched(original, link)

    def test_native_inspection_errors_have_fixed_categories_without_private_data(self):
        original, link = self.seed_native_state()
        for scenario, category in (
            ({"run_status": 125}, "legacy-inspection-failed"),
            ({"raw_response": ""}, "legacy-response-invalid"),
            ({"raw_response": '{"password":"do-not-disclose",'}, "legacy-response-invalid"),
            ({"response": {"password": "do-not-disclose"}}, "legacy-response-invalid"),
            ({"response": {"folders": [{"path": "/bad:path"}]}}, "legacy-response-invalid"),
            ({"response": {"folders": [{"path": str(self.home / "missing-private-folder")}]}},
             "legacy-folder-unavailable"),
        ):
            with self.subTest(category=category, scenario=scenario):
                helper, _, events = self.seam_helper(scenario, native_active=True)
                result = self.invoke(helper=helper, expected_success=False, expected_error=category,
                                     waitForNative=True)
                self.assertNotIn("do-not-disclose", result.stdout + result.stderr)
                self.assertNotIn("private-path", result.stdout + result.stderr)
                self.assertNotIn("missing-private-folder", result.stdout + result.stderr)
                self.assertNotIn("leave the native service running", result.stderr)
                calls = [json.loads(line) for line in events.read_text().splitlines()]
                self.assertEqual([call[0] for call in calls], ["run", "rm"])
                self.assertIn("--pull=never", calls[0])
                self.assert_native_state_untouched(original, link)
    def test_native_inspection_resolves_relative_and_tilde_folder_paths(self):
        original, link = self.seed_native_state()
        sync = self.home / "Sync"
        tilde_sync = self.home / "TildeSync"
        sync.mkdir()
        tilde_sync.mkdir()
        scenario = {"response": {"folders": [
            {"path": "Sync"},
            {"path": "~/TildeSync"},
            {"path": "./Sync"},
        ]}}
        helper, _, events = self.seam_helper(scenario, native_active=True)
        response = self.invoke(helper=helper, waitForNative=True)
        self.assertFalse(response["nativeStartRequired"])
        self.assertTrue(self.metadata()["legacyCaptured"])
        self.assertEqual(set(self.metadata()["legacyPaths"]), {str(sync), str(tilde_sync)})
        self.assertEqual((self.state_dir / "config.xml").read_bytes(), original)

    def test_native_inspection_never_mounts_home_or_ancestors_from_relative_paths(self):
        # Relative and tilde forms must not reach home, its ancestors, or root.
        original, link = self.seed_native_state()
        sync = self.home / "Sync"
        sync.mkdir()
        scenario = {"response": {"folders": [
            {"path": "~"},
            {"path": "~/"},
            {"path": "."},
            {"path": ".."},
            {"path": "Sync/.."},
            {"path": "~/../.."},
            {"path": str(self.home)},
            {"path": "/"},
            {"path": "~/Sync"},
        ]}}
        helper, _, _ = self.seam_helper(scenario, native_active=True)
        response = self.invoke(helper=helper, waitForNative=True)
        self.assertFalse(response["nativeStartRequired"])
        self.assertTrue(self.metadata()["legacyCaptured"])
        self.assertEqual(self.metadata()["legacyPaths"], [str(sync)])
        volumes = [line.removeprefix("Volume=").split(":")[0].replace("%%", "%")
                   for line in self.quadlet.read_text().splitlines() if line.startswith("Volume=")]
        self.assertIn(str(sync), volumes)
        self.assertIn(str(self.state_dir), volumes)
        for volume in volumes:
            if volume == str(self.state_dir):
                continue
            resolved = Path(volume).resolve()
            self.assertNotEqual(resolved, self.home.resolve())
            self.assertNotIn(resolved, self.home.resolve().parents)
        self.assertEqual((self.state_dir / "config.xml").read_bytes(), original)


    def test_native_readiness_retries_only_cli_not_ready_without_hidden_downloads(self):
        original, link = self.seed_native_state()
        folder = self.home / "native folder café"
        folder.mkdir()
        helper, scenario, events = self.seam_helper({"run_status": 1}, native_active=True)
        response = self.invoke(helper=helper, waitForNative=True)
        self.assertTrue(response["nativeStartRequired"])
        self.assert_native_state_untouched(original, link)
        scenario.write_text(json.dumps({"response": {"folders": [{"path": str(folder)}],
                                                      "password": "do-not-disclose"}}))
        response = self.invoke(helper=helper, waitForNative=True)
        self.assertFalse(response["nativeStartRequired"])
        self.assertTrue(self.metadata()["legacyCaptured"])
        self.assertEqual(self.metadata()["legacyPaths"], [str(folder)])
        self.assertNotIn("do-not-disclose", json.dumps(response))
        self.assertEqual((self.state_dir / "config.xml").read_bytes(), original)
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        self.assertEqual([call[0] for call in calls], ["run", "rm", "run", "rm"])
        self.assertTrue(all("--pull=never" in call for call in calls if call[0] == "run"))

    def test_all_deployment_actions_inspect_native_without_acquiring_an_image(self):
        original, link = self.seed_native_state()
        helper, _, events = self.seam_helper({"run_status": 1}, native_active=True)
        for action, extra in (("prepare", {}), ("autostart", {"enabled": True}), ("provisioned", {})):
            with self.subTest(action=action):
                self.invoke(action, helper=helper, expected_success=False,
                            expected_error="legacy-inspection-failed", **extra)
                self.assert_native_state_untouched(original, link)
        calls = [json.loads(line) for line in events.read_text().splitlines()]
        self.assertEqual([call[0] for call in calls], ["run", "rm"] * 3)

    def test_localized_paths_permissions_and_persistent_identity(self):
        documents = self.home / 'Mes documents % & <été> "photos"'
        music = self.home / "Musique"
        documents.mkdir()
        music.mkdir()
        self.set_directories({"DOCUMENTS": documents, "MUSIC": music, "PICTURES": music})
        # Seed managed state before preserving its engine-owned identity files.
        self.invoke()
        identity = {"config.xml": b"<configuration>native identity</configuration>\n",
                    "cert.pem": b"existing certificate\n", "key.pem": b"existing private identity\n"}
        for name, data in identity.items():
            (self.state_dir / name).write_bytes(data)
        response = self.invoke()
        self.assertEqual(response["stateDir"], str(self.state_dir))
        self.assertEqual(response["envFile"], str(self.state_dir / "container.env"))
        self.assertTrue(response["documentsAvailable"])
        self.assertFalse(response["provisioned"])
        self.assertEqual(response["folders"], [
            {"id": "documents", "label": "Documents", "path": str(documents), "paused": False},
            {"id": "music", "label": "Music", "path": str(music), "paused": True},
        ])
        credentials = Path(response["envFile"]).read_text()
        lines = credentials.splitlines()
        self.assertEqual([line.split("=", 1)[0] for line in lines],
                         ["STGUIAPIKEY", "STGUIADDRESS", "BLING_GUI_PASSWORD"])
        key = lines[0].split("=", 1)[1]
        password = lines[2].split("=", 1)[1]
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertRegex(password, r"^[0-9a-f]{64}$")
        self.assertNotEqual(key, password)
        self.assertNotIn(key, json.dumps(response))
        self.assertNotIn(password, json.dumps(response))
        self.invoke()
        self.assertEqual(Path(response["envFile"]).read_text(), credentials)
        for name, data in identity.items():
            self.assertEqual((self.state_dir / name).read_bytes(), data)
        self.assertEqual(stat.S_IMODE(self.state_dir.stat().st_mode), 0o700)
        for path in (Path(response["envFile"]), self.state_dir / "desktop.json", self.quadlet):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_missing_disabled_and_home_aliases_do_not_create_defaults(self):
        alias = self.home / "home-alias"
        alias.symlink_to(self.home, target_is_directory=True)
        self.set_directories({"DOCUMENTS": self.home / "missing docs", "MUSIC": alias})
        response = self.invoke()
        self.assertFalse(response["documentsAvailable"])
        self.assertEqual(response["folders"], [])
        self.assertFalse((self.home / "Documents").exists())
        self.assertFalse((self.home / "missing docs").exists())

    def test_metadata_autostart_and_migration_survive_prepare(self):
        custom = self.home / "legacy sync"
        custom.mkdir()
        self.invoke(extraPaths=[str(custom), str(custom)])
        self.invoke("autostart", enabled=True)
        self.invoke("provisioned")
        metadata = self.metadata()
        metadata["userChoices"] = {"documentsDeleted": True, "label": "My folder", "paused": True}
        (self.state_dir / "desktop.json").write_text(json.dumps(metadata))
        response = self.invoke()
        self.assertTrue(response["provisioned"])
        self.assertEqual(self.metadata(), metadata)
        self.invoke("autostart", enabled=False)
        self.invoke()
        self.assertFalse(self.metadata()["autostart"])
        self.assertEqual(self.metadata()["extraPaths"], [str(custom)])
        self.assertEqual(self.metadata()["userChoices"], metadata["userChoices"])

    def test_credential_file_without_a_password_gains_one_and_keeps_its_key(self):
        self.state_dir.mkdir(mode=0o700)
        env_file = self.state_dir / "container.env"
        key = "ab" * 32
        env_file.write_text(f"STGUIAPIKEY={key}\nSTGUIADDRESS=http://127.0.0.1:18384\n")
        env_file.chmod(0o600)
        response = self.invoke()
        self.assertTrue(response["restartRequired"])
        lines = env_file.read_text().splitlines()
        self.assertEqual(lines[0], f"STGUIAPIKEY={key}")
        self.assertEqual(lines[1], "STGUIADDRESS=http://127.0.0.1:18384")
        self.assertRegex(lines[2], r"^BLING_GUI_PASSWORD=[0-9a-f]{64}$")
        self.assertEqual(stat.S_IMODE(env_file.stat().st_mode), 0o600)
        self.invoke()
        self.assertEqual(env_file.read_text().splitlines(), lines)
        for bad in (f"STGUIAPIKEY={key}\nSTGUIADDRESS=http://127.0.0.1:18384\nBLING_GUI_PASSWORD=short\n",
                    f"STGUIAPIKEY={key}\nSTGUIADDRESS=http://127.0.0.1:18384\nOTHER={'cd' * 32}\n",
                    f"STGUIAPIKEY={key}\nBLING_GUI_PASSWORD={'cd' * 32}\n"):
            env_file.write_text(bad)
            result = self.invoke(expected_success=False)
            self.assertNotIn(key, result.stderr)
            self.assertEqual(env_file.read_text(), bad)

    def test_restart_changes_remain_pending_until_successful_provisioning(self):
        first = self.invoke()
        self.assertTrue(first["restartRequired"])
        self.assertFalse(first["nativeStartRequired"])
        credentials = Path(first["envFile"]).read_text()
        changed = self.invoke(port=19384)
        self.assertTrue(changed["restartRequired"])
        self.assertTrue(self.invoke(port=19384)["restartRequired"])
        self.assertEqual(Path(first["envFile"]).read_text().splitlines()[0], credentials.splitlines()[0])
        provisioned = self.invoke("provisioned", port=19384)
        self.assertFalse(provisioned["restartRequired"])
        self.assertFalse(provisioned["nativeStartRequired"])
        self.assertFalse(self.invoke(port=19384)["restartRequired"])

    def test_folders_configured_in_the_web_ui_are_mounted(self):
        audio = self.home / 'Audio & \'books\' "one"'
        audio.mkdir()
        tilde = self.home / "Tilde Books"
        tilde.mkdir()
        defaults_dir = self.home / "DefaultsTemplate"
        defaults_dir.mkdir()
        commented_dir = self.home / "CommentedOut"
        commented_dir.mkdir()
        missing = self.home / "Gone"
        self.invoke()
        self.invoke("provisioned")
        encoded_audio = (str(audio)
            .replace("&", "&amp;")
            .replace("'", "&#39;")
            .replace('"', "&#34;"))
        (self.state_dir / "config.xml").write_text(
            "<configuration>"
            f'<defaults><folder id="" path="{defaults_dir}"></folder></defaults>'
            f'<!-- <folder id="commented" path="{commented_dir}"></folder> -->'
            f'<folder id="a" path="{encoded_audio}"></folder>'
            '<folder id="t" path="~/Tilde Books"></folder>'
            f'<folder id="b" path="{missing}"></folder>'
            f'<folder id="c" path="{self.home}"></folder>'
            "</configuration>")
        response = self.invoke()
        self.assertTrue(response["restartRequired"])
        text = self.quadlet.read_text()
        escaped_audio = str(audio).replace("%", "%%")
        self.assertIn(f"Volume={escaped_audio}:{escaped_audio}:rw", text)
        self.assertIn(f"Volume={tilde}:{tilde}:rw", text)
        self.assertNotIn(str(defaults_dir), text)
        self.assertNotIn(str(commented_dir), text)
        self.assertNotIn(str(missing), text)
        self.assertNotIn(f"Volume={self.home}:", text)
        (self.state_dir / "config.xml").write_text("<configuration></configuration>")
        self.invoke()
        updated_text = self.quadlet.read_text()
        self.assertNotIn(escaped_audio, updated_text)
        self.assertNotIn(str(tilde), updated_text)

    def test_web_ui_configured_folders_refuse_sensitive_and_outside_home_paths(self):
        audiobooks = self.home / "Audiobooks"
        audiobooks.mkdir()
        dot_ssh = self.home / ".ssh"
        dot_ssh.mkdir()
        dot_systemd = self.home / ".config" / "systemd"
        dot_systemd.mkdir(parents=True)
        sneaky_link = self.home / "SneakyLink"
        sneaky_link.symlink_to(dot_ssh)
        xdg_data = self.home / "data"
        xdg_data.mkdir()
        xdg_cache = self.home / "cache"
        xdg_cache.mkdir()
        outside_home = Path(self.temporary.name) / "outside-home"
        outside_home.mkdir()
        self.invoke()
        forbidden_paths = [
            dot_ssh,
            dot_systemd,
            sneaky_link,
            self.config,
            self.quadlet_dir,
            self.state,
            self.state_dir,
            xdg_data,
            xdg_cache,
            outside_home,
            self.runtime_dir,
        ]
        entries = [f'<folder id="safe" path="{audiobooks}"></folder>']
        for idx, path in enumerate(forbidden_paths):
            entries.append(f'<folder id="f{idx}" path="{path}"></folder>')
        (self.state_dir / "config.xml").write_text("<configuration>" + "".join(entries) + "</configuration>")
        self.invoke()
        text = self.quadlet.read_text()
        self.assertIn(f"Volume={audiobooks}:{audiobooks}:rw", text)
        volume_lines = [line for line in text.splitlines() if line.startswith("Volume=")]
        for path in forbidden_paths:
            escaped = str(path).replace("%", "%%")
            self.assertFalse(
                any(line.startswith(f"Volume={escaped}:{escaped}:") for line in volume_lines),
                f"Forbidden path {path} was mounted in Quadlet: {volume_lines}",
            )

    def test_captured_legacy_paths_survive_explicit_replacement_and_missing_folder(self):
        legacy = self.home / 'Legacy %% "été" sync'
        explicit = self.home / "manual mount"
        legacy.mkdir()
        explicit.mkdir()
        self.invoke(extraPaths=[str(legacy), str(explicit)])
        metadata = self.metadata()
        metadata.update(legacyCaptured=True, legacyPaths=[str(legacy)], restartRequired=True)
        (self.state_dir / "desktop.json").write_text(json.dumps(metadata))
        response = self.invoke(extraPaths=[])
        self.assertTrue(response["restartRequired"])
        self.assertEqual(self.metadata()["extraPaths"], [str(legacy)])
        self.assertIn(f'Volume={str(legacy).replace("%", "%%")}:{str(legacy).replace("%", "%%")}:rw', self.quadlet.read_text())
        self.assertNotIn(str(explicit), self.quadlet.read_text())
        self.invoke("provisioned")
        self.assertFalse(self.invoke()["restartRequired"])
        before = {path: path.read_bytes() for path in (
            self.quadlet, self.state_dir / "container.env", self.state_dir / "desktop.json")}
        legacy.rmdir()
        self.invoke(expected_success=False, expected_error="legacy-folder-unavailable")
        for path, contents in before.items():
            self.assertEqual(path.read_bytes(), contents)

    def test_uninspectable_first_use_preserves_state_without_managed_files(self):
        self.state_dir.mkdir(mode=0o700)
        config = self.state_dir / "config.xml"
        original = b"engine-owned configuration; never parsed by the helper\n"
        config.write_bytes(original)
        result = self.invoke(expected_success=False, serviceName="uninspectable-syncthing-fixture.service",
                             waitForNative=True)
        self.assertIn("restore the packaged syncthing.service", result.stderr)
        self.assertNotIn(original.decode().strip(), result.stderr)
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse((self.state_dir / "container.env").exists())
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertFalse(self.quadlet.exists())

    def test_invalid_native_wait_request_cannot_modify_existing_state(self):
        self.state_dir.mkdir(mode=0o700)
        config = self.state_dir / "config.xml"
        original = b"engine-owned state\n"
        config.write_bytes(original)
        result = self.invoke(expected_success=False, waitForNative="true")
        self.assertIn("waitForNative requires a boolean value", result.stderr)
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse((self.state_dir / "container.env").exists())
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertFalse(self.quadlet.exists())

    def test_stopped_packaged_native_requests_start_without_managed_files(self):
        # Read-only observation: never install/start a native service from this suite.
        live_bus_env = {**self.env}
        if "XDG_RUNTIME_DIR" in self.host_env:
            live_bus_env["XDG_RUNTIME_DIR"] = self.host_env["XDG_RUNTIME_DIR"]
        if "DBUS_SESSION_BUS_ADDRESS" in self.host_env:
            live_bus_env["DBUS_SESSION_BUS_ADDRESS"] = self.host_env["DBUS_SESSION_BUS_ADDRESS"]
        status = subprocess.run(
            ["/usr/bin/systemctl", "--user", "show", "syncthing.service",
             "--property=LoadState", "--property=FragmentPath", "--property=DropInPaths",
             "--property=ActiveState"],
            env=live_bus_env, capture_output=True, text=True, timeout=10,
        )
        properties = dict(line.split("=", 1) for line in status.stdout.splitlines() if "=" in line)
        fragment = properties.get("FragmentPath", "")
        if (status.returncode or properties.get("LoadState") != "loaded" or
                properties.get("DropInPaths") not in ("", VENDOR_DROP_IN) or
                properties.get("ActiveState") not in ("inactive", "failed") or
                fragment not in ("/usr/lib/systemd/user/syncthing.service", "/lib/systemd/user/syncthing.service")):
            self.skipTest("an inactive, unmodified packaged native unit is required")
        self.state_dir.mkdir(mode=0o700)
        identity = {"config.xml": b"opaque native state; no XML parsing\n",
                    "cert.pem": b"native certificate\n", "key.pem": b"native private identity\n"}
        for name, contents in identity.items():
            (self.state_dir / name).write_bytes(contents)
        response = self.invoke(env=live_bus_env)
        self.assertTrue(response["nativeStartRequired"])
        self.assertTrue(response["restartRequired"])
        self.assertFalse(response["provisioned"])
        self.assertEqual(response["envFile"], str(self.state_dir / "container.env"))
        self.assertFalse((self.state_dir / "container.env").exists())
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertFalse(self.quadlet.exists())
        for name, contents in identity.items():
            self.assertEqual((self.state_dir / name).read_bytes(), contents)

    def test_stopped_native_off_removes_only_legacy_link_without_managed_state(self):
        self.state_dir.mkdir(mode=0o700)
        original = b"engine-owned configuration; preserve exactly on explicit off\n"
        config = self.state_dir / "config.xml"
        config.write_bytes(original)
        wants = self.config / "systemd" / "user" / "default.target.wants"
        wants.mkdir(parents=True, mode=0o700)
        link = wants / "syncthing.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        unrelated = wants / "other.service"
        unrelated.symlink_to("/usr/lib/systemd/user/other.service")
        for _ in range(2):
            response = self.invoke("autostart", enabled=False)
            self.assertFalse(response["nativeStartRequired"])
            self.assertFalse(response["restartRequired"])
            self.assertFalse(link.is_symlink())
            self.assertEqual(str(unrelated.readlink()), "/usr/lib/systemd/user/other.service")
            self.assertEqual(config.read_bytes(), original)
            self.assertFalse((self.state_dir / "container.env").exists())
            self.assertFalse((self.state_dir / "desktop.json").exists())
            self.assertFalse(self.quadlet.exists())

    def test_off_does_not_remove_custom_service_link_to_packaged_native_unit(self):
        self.state_dir.mkdir(mode=0o700)
        config = self.state_dir / "config.xml"
        original = b"opaque uninspectable configuration\n"
        config.write_bytes(original)
        wants = self.config / "systemd" / "user" / "default.target.wants"
        wants.mkdir(parents=True, mode=0o700)
        link = wants / "uninspectable-syncthing-fixture.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        self.invoke("autostart", enabled=False, serviceName=link.name)
        self.assertEqual(str(link.readlink()), "/usr/lib/systemd/user/syncthing.service")
        self.invoke(expected_success=False, serviceName=link.name)
        self.assertEqual(config.read_bytes(), original)
        self.assertTrue(link.is_symlink())
        self.assertFalse((self.state_dir / "container.env").exists())
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertEqual(list(self.quadlet_dir.iterdir()), [])

    def test_off_refuses_unsafe_legacy_link_ancestors_without_mutation(self):
        self.state_dir.mkdir(mode=0o700)
        config = self.state_dir / "config.xml"
        original = b"engine-owned state\n"
        config.write_bytes(original)
        outside = self.home / "outside-wants"
        outside.mkdir(mode=0o700)
        link = outside / "syncthing.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        user_units = self.config / "systemd" / "user"
        user_units.mkdir(parents=True, mode=0o700)
        (user_units / "default.target.wants").symlink_to(outside, target_is_directory=True)
        self.invoke("autostart", enabled=False, expected_success=False)
        self.assertEqual(str(link.readlink()), "/usr/lib/systemd/user/syncthing.service")
        self.assertEqual(config.read_bytes(), original)
        self.assertFalse((self.state_dir / "container.env").exists())
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertFalse(self.quadlet.exists())

    def test_native_autostart_link_imports_then_can_be_disabled(self):
        wants = self.config / "systemd" / "user" / "default.target.wants"
        wants.mkdir(parents=True, mode=0o700)
        link = wants / "syncthing.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        self.invoke()
        self.assertFalse(link.is_symlink())
        self.assertTrue(self.metadata()["autostart"])
        self.assertIn("WantedBy=default.target", self.quadlet.read_text())
        self.invoke()
        self.assertTrue(self.metadata()["autostart"])
        self.invoke("autostart", enabled=False)
        self.invoke()
        self.assertFalse(self.metadata()["autostart"])
        self.assertNotIn("WantedBy=default.target", self.quadlet.read_text())
        self.assertFalse(link.is_symlink())

    def test_explicit_autostart_off_overrides_import_without_touching_other_links(self):
        wants = self.config / "systemd" / "user" / "default.target.wants"
        wants.mkdir(parents=True, mode=0o700)
        link = wants / "syncthing.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        self.invoke("autostart", enabled=False)
        self.assertFalse(link.is_symlink())
        self.assertFalse(self.metadata()["autostart"])
        unrelated = self.config / "systemd" / "user" / "custom-syncthing.service"
        link.symlink_to(unrelated)
        self.invoke()
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink(), unrelated)
        self.assertFalse(self.metadata()["autostart"])

    def test_failed_migration_keeps_native_autostart_link(self):
        wants = self.config / "systemd" / "user" / "default.target.wants"
        wants.mkdir(parents=True, mode=0o700)
        link = wants / "syncthing.service"
        link.symlink_to("/usr/lib/systemd/user/syncthing.service")
        self.state_dir.mkdir(mode=0o700)
        (self.state_dir / "config.xml").write_bytes(b"engine-owned configuration\n")
        self.quadlet_dir.mkdir(parents=True, mode=0o700)
        unrelated = b"[Container]\nImage=unrelated.example/image:latest\n"
        self.quadlet.write_bytes(unrelated)
        self.invoke(expected_success=False)
        self.assertTrue(link.is_symlink())
        self.assertEqual(str(link.readlink()), "/usr/lib/systemd/user/syncthing.service")
        self.assertEqual(self.quadlet.read_bytes(), unrelated)
        self.assertFalse((self.state_dir / "desktop.json").exists())
        self.assertFalse((self.state_dir / "container.env").exists())

    def test_unrelated_quadlet_is_not_overwritten(self):
        self.quadlet_dir.mkdir(parents=True, mode=0o700)
        original = b"[Container]\nImage=unrelated.example/image:latest\n"
        self.quadlet.write_bytes(original)
        self.invoke(expected_success=False)
        self.assertEqual(self.quadlet.read_bytes(), original)
        self.assertFalse((self.state_dir / "container.env").exists())

    def test_private_paths_refuse_symlinks_and_hardlinks(self):
        outside = self.home / "outside"
        outside.mkdir(mode=0o755)
        self.state_dir.symlink_to(outside, target_is_directory=True)
        self.invoke(expected_success=False)
        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o755)
        self.assertEqual(list(outside.iterdir()), [])
        self.state_dir.unlink()
        self.state_dir.mkdir(mode=0o700)
        victim = outside / "credential"
        victim.write_text("do not touch\n")
        env_file = self.state_dir / "container.env"
        env_file.symlink_to(victim)
        self.invoke(expected_success=False)
        self.assertEqual(victim.read_text(), "do not touch\n")
        env_file.unlink()
        os.link(victim, env_file)
        self.invoke(expected_success=False)
        self.assertEqual(victim.read_text(), "do not touch\n")

    @unittest.skipUnless(GENERATOR, "real Quadlet generator is required")
    def test_generator_produces_rootless_mounts_and_autostart(self):
        documents = self.home / 'Documents %% <é> "space"'
        documents.mkdir()
        custom = self.home / "Legacy & sync"
        custom.mkdir()
        self.set_directories({"DOCUMENTS": documents})
        response = self.invoke(extraPaths=[str(custom)])
        for enabled in (True, False):
            self.invoke("autostart", enabled=enabled)
            self.invoke()
            result = subprocess.run(
                [GENERATOR, "--user", "--dryrun"],
                env={**self.env, "QUADLET_UNIT_DIRS": str(self.quadlet_dir)},
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("syncthing.service", result.stdout)
            start = next(line for line in result.stdout.splitlines() if line.startswith("ExecStart="))
            args = systemd_arguments(start.removeprefix("ExecStart="))
            def options(*flags):
                for index, value in enumerate(args):
                    if value in flags:
                        yield args[index + 1]
                    else:
                        for flag in flags:
                            if value.startswith(f"{flag}="):
                                yield value[len(flag) + 1:]
                                break
            def option(flag):
                return next(options(flag))
            self.assertEqual(option("--network"), "host")
            self.assertEqual(option("--userns"), "keep-id")
            self.assertEqual(option("--user"), f"{os.getuid()}:{os.getgid()}")
            self.assertEqual(option("--env-file"), response["envFile"])
            envs = dict(re.split("=", value, maxsplit=1) for value in options("-e", "--env"))
            self.assertEqual(envs.get("HOME"), str(self.home))
            self.assertEqual(next(options("-w", "--workdir")), str(self.home))
            volumes = list(options("-v", "--volume"))
            self.assertEqual(set(volumes), {
                f"{self.state_dir}:/var/syncthing/config:rw",
                f"{documents}:{documents}:rw", f"{custom}:{custom}:rw",
            })
            template = (HELPER.parent / "syncthing.container.in").read_text()
            expected_image = re.search(r"^Image=(.+)$", template, re.M).group(1).strip()
            self.assertRegex(expected_image, r"^ghcr\.io/syncthing/syncthing:[^@]+@sha256:[a-f0-9]{64}$")
            image = next(value for value in args if value.startswith("ghcr.io/syncthing/syncthing:"))
            self.assertEqual(image, expected_image)
            security_options = [re.split("[:=]", value, maxsplit=1) for value in options("--security-opt")]
            self.assertIn(["label", "disable"], security_options)
            self.assertNotIn(f"{self.home}:{self.home}:rw", volumes)
            for line in Path(response["envFile"]).read_text().splitlines():
                if not line.startswith("STGUIADDRESS="):
                    self.assertNotIn(line.split("=", 1)[1], result.stdout)
            self.assertEqual("WantedBy=default.target" in result.stdout, enabled)



if __name__ == "__main__":
    unittest.main()
