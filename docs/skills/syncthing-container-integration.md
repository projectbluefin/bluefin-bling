---
name: syncthing-container-integration
version: "1.0"
last_updated: "2026-11-01"
id: syncthing-container-integration
one_line_purpose: Operate the API-backed Sync Folder toggle and its rootless Syncthing Quadlet safely.
entry_point: docs/skills/syncthing-container-integration.md
category: architecture
mcp_compliance_level: partial
optimization_status: draft
status: active
dependencies: [gnome-shell-extension-dev, quick-settings-integration]
tags: [syncthing, containers, quadlet, xdg, gjs]
description: >-
  Use when changing Sync Folder container setup, authenticated REST requests,
  XDG folder defaults, native-service migration, sharing persistence, or pending
  invitation notifications.
metadata:
  type: reference
  context7-sources:
    - /websites/syncthing_net
    - /websites/podman_io_en
    - /websites/gjs-docs_gnome
    - /gnome/libsoup
---

# Syncthing container integration

## When to Use

- Changing `extensions/syncthing-toggle/toggle.js`, `service.js`, or the container template.
- Diagnosing a failed first start, native-service upgrade, or login startup choice.
- Verifying peer sync without exposing real Documents.

## Ownership and desktop UX

The Quick Settings toggle is the primary surface. Keep its `SystemIndicator` container and `quickSettingsItems`, but do not call `_addIndicator()`; no separate panel icon is needed. Sharing Settings opens Syncthing's existing web UI for folder selection and device approval.

`toggle.js` uses asynchronous Soup 3 requests and cancellable subprocesses. `service.js` is a separate, short-lived GJS process: synchronous filesystem checks and XDG lookup belong there, never in the compositor. Copy the **whole extension directory**, including `service.js` and `syncthing.container.in`, when packaging it; a hardcoded JS install list loses runtime assets.

## Container and credentials

The template runs the official image pinned by tag **and** `@sha256:` digest (the tag alone is mutable on the registry; Renovate's `*.container.in` manager in `renovate.json` bumps both together) as the user's UID/GID with `UserNS=keep-id`, dropped capabilities, no new privileges, and host networking. Bind the GUI explicitly to `http://127.0.0.1:<port>`: the image's default `0.0.0.0:8384` is unsafe with host networking. The explicit HTTP scheme also prevents an inherited daemon TLS setting from changing the local client's endpoint. See [official container usage](https://github.com/syncthing/syncthing/blob/main/README-Docker.md) and [runtime overrides](https://docs.syncthing.net/users/syncthing.html).

Use `PodmanArgs=--stop-timeout=30` rather than the newer `StopTimeout` Quadlet key so the same graceful-stop behavior also generates successfully with Podman 4.9. See [the supported 4.9 Quadlet options](https://docs.podman.io/en/v4.9.3/markdown/podman-systemd.unit.5.html).

Acquire the pinned image before native inspection or temporary startup. The helper's `image` action only returns its template reference; the toggle validates it and runs `podman pull --policy=missing --quiet` as a directly owned asynchronous child with `unitStartSeconds`. Cancellation must kill and reap that child before releasing the transition; pulling inside the synchronous helper would orphan Podman when GJS is killed. Keep the helper command bound and native readiness window separate from acquisition. Native inspection uses `--pull=never` and its own short timeout.

Systemd's start job can still pull an absent image, so `systemctl --user start` can legitimately block for minutes. The toggle bounds `start`/`stop`/`restart` by `unitStartSeconds`/`unitStopSeconds`, which must stay above the template's `TimeoutStartSec`/`TimeoutStopSec`; a generic 30 s bound can roll back mid-pull.

State lives under `$XDG_STATE_HOME/syncthing` (normally `~/.local/state/syncthing`). Preserve its certificate, key, config and database; the daemon creates identity itself for a fresh installation. The helper writes private `container.env` and `desktop.json`; state is `0700`, managed files `0600`. `STGUIAPIKEY` and `BLING_GUI_PASSWORD` are two independent OS-random secrets retained across setup calls; a credential file from before the password existed keeps its key and gains a password on the next setup call. Read them asynchronously and send `X-API-Key`; never put either in command argv, logs, notifications or screenshots. Use `Soup.Session({proxy_resolver: null})` so loopback credentials do not follow a system proxy.

The helper runs with the same UID as GNOME Shell, without elevation. It checks configuration/state ancestors for symlinks and unsafe writable modes, requires current-user ownership for private state and the Quadlet directory, and accepts managed files only as current-user-owned, singly linked regular files. Existing Quadlets must carry the management marker; existing desktop metadata and credential files must satisfy their managed formats. Refuse unrelated or unsafe targets rather than overwriting them. These checks and private permissions do not isolate credentials from other processes running as the same user or from root.

API authentication does not replace GUI username/password authentication: with host networking the web page on `127.0.0.1:<port>` is reachable from every local account and from any sandboxed app with network access. The toggle locks the page before configuring folders: read `config/gui`, and add a private password only when static authentication lacks one. Existing complete logins and LDAP remain unchanged. The daemon bcrypt-hashes plaintext passwords and restarts its API listener after GUI changes; await readiness again before provisioning.

The fixed loopback port is not proof of who answers. While the daemon is down or restarting, any local account can listen on it, and the pinned daemon then exits with `address already in use` while systemd keeps the unit `activating`. `_api` therefore reads `/proc/net/tcp` and `/proc/net/tcp6` before every request and sends the key or password only when every listener on the port belongs to the current UID. Check the port stored with the cached credentials, never the live `port` setting: preferences save an edit at once while the daemon and the request URL keep the old port. Load that port from `STGUIADDRESS` in `container.env`, beside the key: GNOME reloads the extension at every screen unlock, so the cache alone does not outlive an edit. Turning sharing on calls the helper several times with long waits in between, so `_transitionTo` reads the `port` setting once and passes it to every helper call; an edit made meanwhile applies the next time sharing is turned on. No listener is a transient, retryable state; another UID is a permanent error with its own message. This does not separate processes that run as the same user, including Flatpak apps, and a small window remains between the check and the connection.

Sharing Settings checks the current GUI username and authentication mode on every click, including after Shell restart. Open the URL stored in the loaded credentials and fall back to the live `port` setting only when none could be loaded, so a port edit mid-session cannot copy a verified password and open another account's listener on the new port. When another account listens on that port, show the port message and do not open the page: browsers send cookies to every port on a host, so the page would receive the user's Syncthing login session. Verify the managed password with `POST /rest/noauth/auth/password`, without `X-API-Key` or reused cookies, and require HTTP 204 before copying it. A different password returns 403; preserve that user login and open the page without copying unrelated credentials. A persistent ownership marker cannot detect a password the user changed. HTTP Basic against `/rest/system/status` is not a substitute: CSRF protection returns 403 even for valid credentials. Keep password verification cancellable, bounded, and redirect-free; discard its session cookie. See [REST authentication](https://docs.syncthing.net/dev/rest.html), [GUI configuration](https://docs.syncthing.net/users/config.html#gui-element), and [the pinned password handler](https://github.com/syncthing/syncthing/blob/v2.1.7/lib/api/api_auth.go).

`SecurityLabelDisable=true` is a deliberate, human-approved tradeoff for this rootless container: existing desktop SELinux labels remain unchanged, but container SELinux confinement is disabled. DAC, user namespace and restricted mounts remain. Do not silently replace this with recursive `:Z` relabeling of user directories.

## XDG presets and consent

Read the [standard shell-format XDG configuration](https://www.freedesktop.org/wiki/Software/xdg-user-dirs/) in the standalone helper with a fixed POSIX shell lookup: quote the configuration filename and print the predefined directory variable without re-evaluating its value. GLib can retain literal backslashes, while older `xdg-user-dir` scripts split configuration paths containing spaces and re-evaluate quoted directory values. Directory types come only from the helper's fixed preset list, never request/settings input; this reads the same user-owned shell configuration as the XDG utility, without elevation. Check that each path exists and is a directory. Skip disabled/unset/missing directories, the home directory, and root/ancestors; do not create a guessed `~/Documents` or mount the whole home.

Use stable ASCII IDs independently of localized or relocated paths. Documents is initially unpaused; Music, Pictures, Videos and Templates are paused opt-ins when available. Mount selected paths at their same absolute container paths so existing folder configuration remains valid.

Obtain local identity from `GET /rest/system/status` (`myID`). Folder defaults can contain **peers**, so override `devices` with the local device only. Add initial missing folders through the granular [configuration endpoints](https://docs.syncthing.net/rest/config.html). Preserve existing IDs/paths, sharing permissions, labels and paused choices. The successful provisioning marker prevents later clicks from recreating deleted presets. Unpausing a preset does not authorize sharing it with a peer; approval remains explicit.

Pairing a device does not grant it access to a preset: each folder must be
explicitly shared with that device on both computers. Do not enable automatic
folder acceptance as a shortcut for this consent; it can re-share a folder
after a user stopped sharing it. See the approved design and test evidence in
[issue #82](https://github.com/projectbluefin/bluefin-bling/issues/82).

## Native migration and persistence

First-use migration must preserve existing folders, not merely XDG presets. A running native daemon is inspected through the official container's supported `cli config dump-json`, an authenticated REST client with a read-only state mount. Parse only its `folders` array; the root response contains private GUI values and must never be logged. `cli config folders dump-json` is **not** supported by the pinned image.

Return only fixed migration error codes to Shell for inspection failure, invalid folder responses, or unavailable paths. Map them to localized user messages without exposing helper stderr, API output, credentials, or full configuration dumps.

Native Syncthing resolves `~` against `$HOME` and relative folder paths (`path="Sync"`) against its working directory, which systemd user units set to `$HOME`. During migration, `service.js:legacyFolders()` normalizes both relative and `~` folder paths to canonical absolute paths against the host user home before validation and volume generation. The Quadlet template sets `Environment=HOME=@HOME@` and `WorkingDir=@WORKDIR@` (with `HOME` quoted and `%` escaped), so relative and tilde folder paths in an existing `config.xml` resolve to the mounted host directories rather than failing inside the container. In `toggle.js`, `_provision()` normalizes existing folder paths when checking for duplicates so relative or tilde presets match their absolute host paths.

For a stopped native installation, the helper authorizes temporary startup only for the unmodified, root-owned packaged `syncthing.service`. Fedora's systemd package adds `/usr/lib/systemd/user/service.d/10-timeout-abort.conf` to every user service, so `DropInPaths` is never empty on Fedora-based images such as Utah; the helper accepts that one root-owned file and refuses any other drop-in. The user's on request starts it, waits for the explicit bounded readiness handshake, captures paths, and restarts into the generated container. Unknown units or unsafe/unavailable folders fail without overwriting state. Roll back only a service this request started, never an already-running user's service.

Temporary-native rollback owns its subprocess deadline independently of the indicator. `disable()` cannot await it: publish the old transition's completion in the module-level cleanup barrier, and make successor state reads wait for it. Cancelled subprocesses must be killed and reaped before that barrier settles, even if a successor is disabled while waiting.

Persist captured migration mounts separately from explicit extra mounts. Preserve restart intent until successful health/provisioning acknowledgement. Remove only the owned legacy `default.target.wants/syncthing.service` link to the known packaged native unit; leaving it behind defeats an off choice at the next login.

New persistence comes from Quadlet's `[Install] WantedBy=default.target`, followed by `daemon-reload`; generated services cannot be enabled with `systemctl enable`, including the managed `syncthing.service` that Quadlet generates under `/run/user/<uid>/systemd/generator/`. A toggle-on still sets login intent by default; the explicit "Start on login" preference keeps that intent across a session stop, and applies through the same `autostart` helper on the next start/stop. Automatic metered pause does not erase the user's persistent on intent. Start/Stop only leaves login intent unchanged unless "Start on login" is on, in which case the explicit login preference still keeps the unit enabled at login. See [Quadlet enable semantics](https://docs.podman.io/en/latest/markdown/podman-systemd.unit.5.html).

When a metered connection defers a request to start sharing, the toggle saves it in `resume-when-unmetered` until it can start the service. Use the same Start on login override when saving and restoring this request as when applying login startup. This lets a request made with both preferences on survive logout and wait for an unmetered connection.

Folders created later in the web UI exist only in the state's `config.xml`. On every helper run, `service.js` mounts each configured folder path that is an existing, user-owned non-hidden directory strictly under `$HOME` (refusing home, root, ancestors, dot-directories/symlinks to them, paths outside `$HOME`, and XDG config/data/state/cache trees), so the generated Quadlet gives the daemon access after the next restart. Without the mount the daemon fails with `mkdir ...: permission denied` for a path that exists on the host ([issue #316](https://github.com/projectbluefin/bluefin-bling/issues/316)). These mounts are derived, not persisted; deleting a folder in the web UI drops its mount at the next helper run.

Retiring a custom share is a configuration operation, not a data deletion. Remove its peer offers on every sharing host before deleting its folder definition through `/rest/config/folders/<id>`; otherwise a peer with `autoAcceptFolders` can offer it again. Remove its mount from both `extraPaths` and captured `legacyPaths` in `desktop.json`, then use `service.js` to regenerate the Quadlet and acknowledge provisioning only after restart/API health. Clearing explicit extras alone preserves captured migration mounts. Compare user-file inventories separately from `.stfolder` metadata, which Syncthing removes when a folder is unconfigured.

## Pending invitations

Read `cluster/pending/devices` and `cluster/pending/folders` through the authenticated API. Device offers are keyed by device ID; folder offers by **folder ID and offering device ID**, so a second peer offering the same folder is new. Replace announcement memory only after both responses are valid and the request is still current. Transport, HTTP and JSON failures preserve it; a successful empty response removes resolved offers, allowing a later re-offer to notify again. Overlapping polls share one in-flight read. This memory is per indicator instance, not durable sharing approval: notifications never accept a device or folder. Offers for enabled standard folders from paired devices point to the Sync Folder menu; all other invitations still point to Sharing Settings. Invitation checks pause while the screen is locked, so new offers notify at the first poll after unlock. Notification text never includes device names, including in retained lock-screen history.

## Explicit per-device sharing

`sharing.js` owns the standard-folder filter, sharing states, and granular REST mutations. `toggle.js` supplies its authenticated cancellable API, renders one device submenu with an action per enabled preset, and reuses the pending-invitation poll. Opening the menu invalidates an older poll and starts a fresh read with a 4.5-second overall deadline. A mutation has a nine-second deadline including confirmation; failures report refusal or uncertainty and refresh from the daemon, never optimistically show the requested state.

Every share or accept requires the user's action for that folder and device. Automatic acceptance stays off; neither pairing, unpausing, startup nor receiving an offer may call `changeSharing`. Read the folder and paired device again at activation, then PATCH only `devices` on the folder and `ignoredFolders` on the device. Other folder settings, existing peers and device choices remain untouched. Do not change default-device or default-folder settings.

Stopping must remove the peer from the folder **before** writing its durable ignored-folder entry. Syncthing 2.1.5's `DeviceConfiguration.prepare` removes ignore entries for folders still shared with that device, so reversing these calls silently loses suppression. Sharing again removes just that folder's ignore. A partial failure is reported as unconfirmed and followed by a read; do not claim success from the first write alone. See [upstream implementation](https://github.com/syncthing/syncthing/blob/v2.1.5/lib/config/deviceconfiguration.go).

For connected devices, `/rest/db/completion` reports `remoteState: "valid"` once the peer shares the folder; other values mean waiting. Offline devices show only local membership. An ignored offer is neither an Accept action nor a notification; an offered row lists Accept and Decline, and Decline writes the same durable ignore as Stop sharing. Device names use bounded plain-text labels. Session updates clear the device section and cancel sharing reads; a change the user already started still finishes both of its writes, so a lock between them cannot leave a peer unshared but not ignored. Check session permission and generation before starting a change and around every read so late reads or retained callbacks cannot expose names or start a write while locked.

## Red Flags

- Editing daemon XML while it runs: its next save can overwrite external edits. Use its live API.
- Guessing local identity from XML order or defaults; inheriting peers into a new folder.
- Announcing success from container spawn alone, or letting a delayed on override a newer off.
- Clearing invitation memory on network/HTTP/JSON failure. Folder offers are keyed by folder **and offering device**.
- Treating module reload as fresh code. GNOME may reject a new extension version in the current session; save work and log out/in rather than weakening production guards.
- Testing with real Documents before explicit sharing approval. Use disposable folders and compare file hashes on every peer.
- Waiting on real Syncthing peers with default redial timing. After three forced redials in two minutes, a dropped link waits `reconnectionIntervalS` (20s in a generated config) per address; sharing a folder can itself drop the link while the folder restarts. Set the disposable peers' `reconnectionIntervalS` to 5 (Syncthing raises anything lower to 5) so each reconnect takes at most about 5s.

## Verification

```bash
python3 -m unittest discover -s tests -t tests -v
# Deferred starts across logout, including when both login preferences are on
python3 -m unittest discover -s tests -t tests -p test_syncthing_toggle_behavior.py -k MeteredRequestAcrossSessionsTests -v
# Controller/menu sharing behavior and optional real loopback-only peer proof
python3 -m unittest discover -s tests -t tests -v -p 'test_syncthing_sharing_behavior.py'
SYNCTHING_TEST_BINARY=/path/to/syncthing python3 -m unittest discover -s tests -t tests -v -p 'test_syncthing_sharing_integration.py'
# Re-derive sharing ownership, deadlines, consent and ignored-offer ordering
rg -n 'changeSharing|ignoredFolders|remoteState|4500|9000|_sharingAllowed|_sharingEpoch' extensions/syncthing-toggle/{sharing,toggle}.js
# Real helper dependencies and guarded coverage: see extension-validation.md
python3 -m unittest discover -s tests -t tests -v -p 'test_syncthing_service_behavior.py'
# Re-derive private-file ownership and request/credential handling from shipped sources
grep -nE 'function (directory|ownedFile|writePrivate|apiKey|prepare)|STGUIADDRESS=|Refusing to overwrite' extensions/syncthing-toggle/service.js
grep -nE 'proxy_resolver|X-API-Key|cluster/pending|offeredBy|_announcedPending' extensions/syncthing-toggle/toggle.js
systemctl --user show syncthing.service -p FragmentPath -p SourcePath -p ActiveState
podman ps --filter name=systemd-syncthing --format '{{.Names}} {{.Image}} {{.Status}}'
gnome-extensions info syncthing-toggle@projectbluefin.io
```

Read [`extension validation`](extension-validation.md) for GJS, XDG utility,
generator and packaged-native-unit prerequisites and skip behavior. Node harness
or generator success is not proof of the desktop surface or real peer sync.

In disposable VM harnesses, wait for the real user manager and `/run/user/<uid>/bus`, then run bounded one-shot settings reads on that bus with `GIO_USE_VFS=local`. Preserve partial logs and stop on failed prerequisites. A user-manager restart tests login-unit intent, not a full reboot/GDM login; HTTP 200 login HTML does not prove authenticated REST access.

For runtime proof, use a unique test subdirectory inside an empty, already-mounted XDG preset such as Templates; capture its full configuration, temporarily share it only with approved peers, and restore it afterwards. A new path outside existing mounts requires container regeneration/restart, and sharing an existing populated folder transfers its real data. Write distinct fixtures on every node and compare explicit fixture SHA-256 hashes, excluding node-local `.stfolder` markers. Pause the test folder on one node, prove an active peer receives a new fixture while the paused node does not, then resume and prove convergence. Check `/rest/db/status` and `/rest/db/completion` for each tested folder: `/rest/system/error` alone does not report all folder failures. Recreate a container and verify identity and user-edited folder choices survive. Remove only test-owned files; restore folder sharing/pause choices and any test mounts. Retain real peer approvals only when the user requested them.
