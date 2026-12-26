// Standalone child process: synchronous I/O must never run in GNOME Shell.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import System from 'system';

const OWNER = 'bluefin-bling/syncthing-toggle';
const MARKER = '# Managed by bluefin-bling syncthing-toggle; do not replace with an unrelated unit.';
const UID = new Gio.Credentials().get_unix_user();
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', {fatal: true});
const ATTRIBUTES = 'standard::type,standard::is-symlink,unix::uid,unix::mode,unix::nlink';
const NATIVE_UNIT_PATHS = ['/usr/lib/systemd/user/syncthing.service', '/lib/systemd/user/syncthing.service'];
// Fedora's systemd package applies this drop-in to every user service, so it is
// not a change to the Syncthing unit. Any other drop-in still counts as one.
const VENDOR_DROP_IN = '/usr/lib/systemd/user/service.d/10-timeout-abort.conf';

function file(path) {
    return Gio.File.new_for_path(path);
}

function info(path) {
    try {
        return file(path).query_info(ATTRIBUTES, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
    } catch (error) {
        if (error.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.NOT_FOUND))
            return null;
        throw error;
    }
}

function absolutePath(path) {
    if (typeof path !== 'string' || !GLib.path_is_absolute(path) || /[\x00-\x1f\x7f:]/.test(path))
        throw new Error('Paths must be absolute and contain no control characters or colons');
    return GLib.canonicalize_filename(path, null);
}

function resolveLegacyFolderPath(rawPath, home) {
    if (typeof rawPath !== 'string' || !rawPath || /[\x00-\x1f\x7f:]/.test(rawPath))
        throw new Error('Paths must be valid strings and contain no control characters or colons');
    let path = rawPath;
    if (path === '~')
        path = home;
    else if (path.startsWith('~/'))
        path = GLib.build_filenamev([home, path.slice(2)]);
    else if (!GLib.path_is_absolute(path))
        path = GLib.build_filenamev([home, path]);
    return absolutePath(path);
}

// Never follow a credential or configuration symlink, including its ancestors.
function directory(path, privateMode = false) {
    const parent = GLib.path_get_dirname(path);
    if (parent !== path)
        directory(parent);
    let entry = info(path);
    if (!entry) {
        file(path).make_directory(null);
        file(path).set_attribute_uint32('unix::mode', 0o700, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
        entry = info(path);
    }
    if (entry.get_is_symlink() || entry.get_file_type() !== Gio.FileType.DIRECTORY)
        throw new Error('Configuration directory is not a real directory');
    const mode = entry.get_attribute_uint32('unix::mode');
    // Sticky system temporary directories are safe parents for isolated test homes.
    if ((mode & 0o022) && !(mode & 0o1000))
        throw new Error('Configuration directory has unsafe writable ancestors');
    if (privateMode) {
        if (entry.get_attribute_uint32('unix::uid') !== UID)
            throw new Error('Private directory is not owned by the current user');
        file(path).set_attribute_uint32('unix::mode', 0o700, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
    }
}

function ownedFile(path) {
    const entry = info(path);
    if (entry && (entry.get_is_symlink() || entry.get_file_type() !== Gio.FileType.REGULAR ||
        entry.get_attribute_uint32('unix::uid') !== UID || entry.get_attribute_uint32('unix::nlink') !== 1))
        throw new Error('Managed file is not a safe, singly linked file owned by the current user');
    return entry;
}

function readOwned(path) {
    if (!ownedFile(path))
        return null;
    const [ok, contents] = file(path).load_contents(null);
    if (!ok)
        throw new Error('Could not read managed file');
    return decoder.decode(contents);
}

function writePrivate(path, contents) {
    ownedFile(path);
    file(path).replace_contents(encoder.encode(contents), null, false,
        Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
    file(path).set_attribute_uint32('unix::mode', 0o600, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, null);
}

function command(argv, allowFailure = false) {
    const process = Gio.Subprocess.new(argv, Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE);
    const [ok, stdout] = process.communicate_utf8(null, null);
    if (!ok || !process.get_successful()) {
        if (allowFailure)
            return null;
        const error = new Error('Required system lookup failed');
        error.exitStatus = ok && process.get_if_exited() ? process.get_exit_status() : null;
        throw error;
    }
    return stdout.replace(/\n$/, '');
}

function userDirectory(type) {
    // The XDG file is shell syntax. Older xdg-user-dir scripts leave its
    // config path unquoted and re-evaluate directory values, losing literal quotes.
    const lookup = 'config="${XDG_CONFIG_HOME:-$HOME/.config}/user-dirs.dirs"\n' +
        '[ -f "$config" ] || exit 0\n' +
        '. "$config"\n' +
        `printf '%s\\n' "\${XDG_${type}_DIR-}"\n`;
    return command(['/usr/bin/sh', '-c', lookup]);
}

function legacyRunning(serviceName) {
    const output = command(['/usr/bin/timeout', '--kill-after=2', '5', '/usr/bin/systemctl',
        '--user', 'show', serviceName, '--property=ActiveState', '--property=MainPID'], true);
    if (output === null)
        return false;
    const properties = Object.fromEntries(output.split('\n').map(line => line.split('=')));
    if (properties.ActiveState !== 'active' || !/^[1-9]\d*$/.test(properties.MainPID ?? ''))
        return false;
    try {
        const processPath = `/proc/${properties.MainPID}`;
        if (info(processPath)?.get_attribute_uint32('unix::uid') !== UID)
            throw new Error('Service process is not owned by the current user');
        // A daemon-reload can change FragmentPath while the old native process still runs.
        return GLib.path_get_basename(GLib.file_read_link(`${processPath}/exe`).replace(/ \(deleted\)$/, '')) === 'syncthing';
    } catch (_) {
        throw new Error('Could not inspect the active service process');
    }
}

function trustedSystemFile(path, allowedPaths) {
    const entry = info(path);
    if (!entry || entry.get_is_symlink() || entry.get_file_type() !== Gio.FileType.REGULAR ||
        entry.get_attribute_uint32('unix::uid') !== 0 || (entry.get_attribute_uint32('unix::mode') & 0o022))
        return false;
    const resolved = command(['/usr/bin/realpath', '-e', '--', path], true);
    if (!allowedPaths.includes(resolved))
        return false;
    // Resolve the packaged /lib alias, but never trust user-writable unit ancestors.
    let parent = GLib.path_get_dirname(resolved);
    while (true) {
        const ancestor = info(parent);
        if (!ancestor || ancestor.get_is_symlink() || ancestor.get_file_type() !== Gio.FileType.DIRECTORY ||
            ancestor.get_attribute_uint32('unix::uid') !== 0 || (ancestor.get_attribute_uint32('unix::mode') & 0o022))
            return false;
        const next = GLib.path_get_dirname(parent);
        if (next === parent)
            break;
        parent = next;
    }
    return true;
}

function knownNativeUnit(serviceName, activeRequired = false) {
    if (serviceName !== 'syncthing.service')
        return false;
    const output = command(['/usr/bin/timeout', '--kill-after=2', '5', '/usr/bin/systemctl',
        '--user', 'show', serviceName, '--property=LoadState', '--property=FragmentPath',
        '--property=DropInPaths', '--property=ActiveState'], true);
    if (output === null)
        return false;
    const properties = Object.fromEntries(output.split('\n').map(line => line.split('=')));
    const states = activeRequired ? ['active'] : ['inactive', 'failed', 'activating'];
    if (properties.LoadState !== 'loaded' || !['', VENDOR_DROP_IN].includes(properties.DropInPaths) ||
        !states.includes(properties.ActiveState) ||
        !NATIVE_UNIT_PATHS.includes(properties.FragmentPath))
        return false;
    return trustedSystemFile(properties.FragmentPath, NATIVE_UNIT_PATHS) &&
        (properties.DropInPaths === '' || trustedSystemFile(VENDOR_DROP_IN, [VENDOR_DROP_IN]));
}

function migrationError(code) {
    const messages = {
        'legacy-inspection-failed': 'Could not inspect legacy folders; retry file sharing setup',
        'legacy-response-invalid': 'The legacy service returned an invalid folder response',
        'legacy-folder-unavailable': 'A legacy folder is unavailable or unsafe',
    };
    return Object.assign(new Error(messages[code]), {migrationCode: code});
}

function legacyFolders(stateDir, image, gid, home, waitForNative = false) {
    const name = `syncthing-folder-inspection-${UID}-${GLib.uuid_string_random()}`;
    try {
        // conmon's timeout and --rm also bound cleanup if this helper is cancelled.
        let output;
        try {
            output = command(['/usr/bin/timeout', '--kill-after=2', '20', '/usr/bin/podman',
                'run', '--pull=never', '--rm', '--name', name, '--timeout=20', '--network=host', '--userns=keep-id',
                '--user', `${UID}:${gid}`, '--security-opt=label=disable', '--security-opt=no-new-privileges',
                '--cap-drop=all', '--log-driver=none', '--env=HOME=/var/syncthing',
                '--env=STHOMEDIR=/var/syncthing/config', '--env=STGUIADDRESS=', '--env=STGUIAPIKEY=',
                '--volume', `${stateDir}:/var/syncthing/config:ro`, image,
                'cli', 'config', 'dump-json']);
        } catch (error) {
            // Only a requested, temporary native start may wait for the CLI endpoint.
            // Never retry spawn/image errors or the JSON/path validation below.
            if (waitForNative && error.exitStatus === 1)
                return null;
            throw error;
        }
        // The root dump includes private GUI values; only folder paths leave this helper.
        let configuration;
        try {
            configuration = JSON.parse(output);
        } catch (_) {
            throw migrationError('legacy-response-invalid');
        }
        const folders = configuration?.folders;
        if (!Array.isArray(folders) || folders.some(folder => !folder || typeof folder.path !== 'string'))
            throw migrationError('legacy-response-invalid');
        const paths = [];
        for (const folder of folders) {
            let path;
            try {
                path = resolveLegacyFolderPath(folder.path, home);
            } catch (_) {
                throw migrationError('legacy-response-invalid');
            }
            let target;
            try {
                target = existingDirectory(path, home);
            } catch (_) {
                throw migrationError('legacy-folder-unavailable');
            }
            if (target)
                paths.push(target.path);
            else if (!file(path).query_exists(null) ||
                file(path).query_file_type(Gio.FileQueryInfoFlags.NONE, null) !== Gio.FileType.DIRECTORY)
                throw migrationError('legacy-folder-unavailable');
            // Home/root and ancestors remain excluded by the mount safety policy.
        }
        return [...new Set(paths)];
    } catch (error) {
        // Neither REST output nor daemon credentials may appear in helper errors.
        throw error.migrationCode ? error : migrationError('legacy-inspection-failed');
    } finally {
        command(['/usr/bin/timeout', '--kill-after=2', '5', '/usr/bin/podman',
            'rm', '--force', '--time=1', '--ignore', name], true);
    }
}

function randomKey() {
    const stream = file('/dev/urandom').read(null);
    const chunks = [];
    let remaining = 32;
    try {
        while (remaining > 0) {
            const bytes = stream.read_bytes(remaining, null).get_data();
            if (!bytes.length)
                throw new Error('OS random source returned no bytes');
            chunks.push(...bytes);
            remaining -= bytes.length;
        }
    } finally {
        stream.close(null);
    }
    return chunks.map(byte => byte.toString(16).padStart(2, '0')).join('');
}

// The GUI password is a second OS-random secret the toggle hands to the daemon
// once over the API, so the web page is never left open to other local programs.
// Files written before it existed have two lines; keep their key and add one.
function credentials(contents) {
    if (contents === null)
        return {key: randomKey(), guiPassword: randomKey()};
    const lines = contents.trimEnd().split('\n');
    const key = lines.find(line => line.startsWith('STGUIAPIKEY='))?.slice(12);
    const guiPassword = lines.find(line => line.startsWith('BLING_GUI_PASSWORD='))?.slice(19);
    if (![2, 3].includes(lines.length) || !/^[a-f0-9]{64}$/.test(key ?? '') ||
        !lines.some(line => /^STGUIADDRESS=(?:http:\/\/)?127\.0\.0\.1:\d+$/.test(line)) ||
        (lines.length === 3) !== (guiPassword !== undefined) ||
        (guiPassword !== undefined && !/^[a-f0-9]{64}$/.test(guiPassword)))
        throw new Error('Existing credential file is not a managed environment file');
    return {key, guiPassword: guiPassword ?? randomKey()};
}

function quote(value) {
    // Quadlet removes these quotes; %% survives systemd's specifier expansion.
    return `"${value.replaceAll('\\', '\\\\').replaceAll('"', '\\"').replaceAll('%', '%%')}"`;
}

function existingDirectory(path, home) {
    if (!path)
        return null;
    const canonical = absolutePath(path);
    // Ordinary data directories may be symlinks; resolve to reject a disguised home/root mount.
    if (!file(canonical).query_exists(null))
        return null;
    if (file(canonical).query_file_type(Gio.FileQueryInfoFlags.NONE, null) !== Gio.FileType.DIRECTORY)
        return null;
    const resolved = command(['/usr/bin/realpath', '-e', '--', canonical]);
    if (resolved === home || resolved === '/' || home.startsWith(`${resolved}/`))
        return null;
    return {path: canonical, resolved};
}

function decodeXmlEntities(value) {
    const entities = {amp: '&', lt: '<', gt: '>', quot: '"', apos: "'"};
    return value.replace(/&(?:(amp|lt|gt|quot|apos)|#(\d+)|#x([0-9a-fA-F]+));/g, (match, named, dec, hex) => {
        if (named)
            return entities[named];
        const cp = dec ? Number.parseInt(dec, 10) : Number.parseInt(hex, 16);
        if (!Number.isInteger(cp) || cp < 0 || cp > 0x10FFFF || (cp >= 0xD800 && cp <= 0xDFFF))
            return match;
        return String.fromCodePoint(cp);
    });
}

// Folders added in the Syncthing web UI live only in config.xml. Mount any that
// already exist as directories so the container can reach them after a restart.
function configuredFolderPaths(stateDir, home) {
    const contents = readOwned(GLib.build_filenamev([stateDir, 'config.xml']));
    if (contents === null)
        return [];
    const stripped = contents
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/<defaults\b[^>]*>[\s\S]*?<\/defaults>/g, '');
    const paths = [];
    for (const [, attributes] of stripped.matchAll(/<folder\s([^>]*)>/g)) {
        const raw = attributes.match(/(?:^|\s)path=(?:"([^"]*)"|'([^']*)')/);
        const value = raw?.[1] ?? raw?.[2];
        if (!value)
            continue;
        try {
            paths.push(resolveLegacyFolderPath(decodeXmlEntities(value), home));
        } catch (_) {
            // Unusable paths stay unmounted; the daemon reports them itself.
        }
    }
    return paths;
}

function configuredFolderForbiddenRoots(stateDir, quadletDir) {
    const candidates = [
        GLib.get_user_config_dir(),
        GLib.get_user_data_dir(),
        GLib.get_user_state_dir(),
        GLib.get_user_cache_dir(),
        stateDir,
        quadletDir,
    ];
    const roots = new Set();
    for (const candidate of candidates) {
        if (!candidate)
            continue;
        try {
            const canonical = absolutePath(candidate);
            roots.add(canonical);
            if (file(canonical).query_exists(null)) {
                const resolved = command(['/usr/bin/realpath', '-e', '--', canonical], true);
                if (resolved)
                    roots.add(resolved);
            }
        } catch (_) {
            // Ignore malformed XDG overrides here; safe-path checks still enforce $HOME/non-dot bounds.
        }
    }
    return [...roots];
}

function isSafeConfiguredFolder(target, home, forbiddenRoots) {
    if (!target.resolved.startsWith(`${home}/`))
        return false;
    if (info(target.resolved)?.get_attribute_uint32('unix::uid') !== UID)
        return false;
    if (target.resolved.slice(home.length + 1).split('/').some(segment => segment.startsWith('.')))
        return false;
    if (target.path.startsWith(`${home}/`) &&
        target.path.slice(home.length + 1).split('/').some(segment => segment.startsWith('.')))
        return false;
    for (const root of forbiddenRoots) {
        for (const candidate of [target.resolved, target.path]) {
            if (candidate === root || candidate.startsWith(`${root}/`) || root.startsWith(`${candidate}/`))
                return false;
        }
    }
    return true;
}

function nativeAutostartLink(serviceName) {
    if (serviceName !== 'syncthing.service')
        return null;
    const path = GLib.build_filenamev([GLib.get_user_config_dir(), 'systemd', 'user',
        'default.target.wants', serviceName]);
    const entry = info(path);
    if (!entry?.get_is_symlink())
        return null;
    const target = GLib.file_read_link(path);
    const resolved = GLib.canonicalize_filename(target, GLib.path_get_dirname(path));
    if (!NATIVE_UNIT_PATHS.includes(resolved))
        return null;
    directory(GLib.path_get_dirname(path));
    if (entry.get_attribute_uint32('unix::uid') !== UID ||
        info(GLib.path_get_dirname(path)).get_attribute_uint32('unix::uid') !== UID)
        throw new Error('Native autostart link is not owned by the current user');
    return {path, target};
}

function removeNativeAutostartLink(serviceName, nativeLink) {
    if (!nativeLink)
        return;
    const current = nativeAutostartLink(serviceName);
    if (!current || current.target !== nativeLink.target)
        throw new Error('Native autostart link changed during setup');
    file(nativeLink.path).delete(null);
}

function prepare(request) {
    if (!['image', 'prepare', 'autostart', 'provisioned'].includes(request.action) ||
        !Number.isInteger(request.port) || request.port < 1 || request.port > 65535 ||
        typeof request.serviceName !== 'string' ||
        !/^[a-zA-Z0-9_][a-zA-Z0-9_.:@-]*\.service$/.test(request.serviceName))
        throw new Error('Invalid deployment request');
    if (request.action === 'autostart' && typeof request.enabled !== 'boolean')
        throw new Error('Autostart requires a boolean enabled value');
    if (request.extraPaths !== undefined && !Array.isArray(request.extraPaths))
        throw new Error('extraPaths must be an absolute path array');
    if (request.waitForNative !== undefined && typeof request.waitForNative !== 'boolean')
        throw new Error('waitForNative requires a boolean value');

    const templateFile = Gio.File.new_for_uri(import.meta.url).get_parent().get_child('syncthing.container.in');
    const [ok, templateBytes] = templateFile.load_contents(null);
    if (!ok)
        throw new Error('Could not load container template');
    let template = decoder.decode(templateBytes);
    const image = template.match(/^Image=(\S+)$/m)?.[1];
    if (!image)
        throw new Error('Container template has no image');
    if (request.action === 'image')
        return {image};

    const stateDir = absolutePath(GLib.build_filenamev([GLib.get_user_state_dir(), 'syncthing']));
    const quadletDir = absolutePath(GLib.build_filenamev([GLib.get_user_config_dir(), 'containers', 'systemd']));
    directory(stateDir, true);
    directory(quadletDir);
    if (info(quadletDir).get_attribute_uint32('unix::uid') !== UID)
        throw new Error('Quadlet directory is not owned by the current user');
    const envFile = GLib.build_filenamev([stateDir, 'container.env']);
    const metadataFile = GLib.build_filenamev([stateDir, 'desktop.json']);
    const quadletFile = GLib.build_filenamev([quadletDir, `${request.serviceName.slice(0, -8)}.container`]);
    const previousQuadlet = readOwned(quadletFile);
    if (previousQuadlet !== null && previousQuadlet.split('\n')[0] !== MARKER)
        throw new Error('Refusing to overwrite an unrelated Quadlet definition');
    const previousMetadata = readOwned(metadataFile);
    let metadata = previousMetadata === null ? {
        managedBy: OWNER, provisioned: false, autostart: false, extraPaths: [],
    } : JSON.parse(previousMetadata);
    if (metadata.managedBy !== OWNER || typeof metadata.provisioned !== 'boolean' ||
        typeof metadata.autostart !== 'boolean' || !Array.isArray(metadata.extraPaths) ||
        (metadata.legacyPaths !== undefined && !Array.isArray(metadata.legacyPaths)) ||
        (metadata.legacyCaptured !== undefined && typeof metadata.legacyCaptured !== 'boolean') ||
        (metadata.restartRequired !== undefined && typeof metadata.restartRequired !== 'boolean'))
        throw new Error('Existing desktop metadata is not a managed configuration');
    const nativeLink = nativeAutostartLink(request.serviceName);
    if (nativeLink)
        metadata = {...metadata, autostart: true};
    const nativeActive = legacyRunning(request.serviceName);
    const uninspectedLegacy = previousMetadata === null &&
        file(GLib.build_filenamev([stateDir, 'config.xml'])).query_exists(null);
    if (!nativeActive && uninspectedLegacy) {
        const response = {stateDir, envFile, folders: [], provisioned: false,
            documentsAvailable: false, restartRequired: false, nativeStartRequired: false};
        // Off must not fabricate migration metadata that would skip later inspection.
        if (request.action === 'autostart' && request.enabled === false) {
            removeNativeAutostartLink(request.serviceName, nativeLink);
            return response;
        }
        if (request.action !== 'prepare' || !knownNativeUnit(request.serviceName))
            throw new Error('Existing Syncthing state cannot be inspected safely; restore the packaged syncthing.service without overrides, then retry');
        // The caller owns this temporary start; no managed credentials or units exist yet.
        return {...response, nativeStartRequired: true, restartRequired: true};
    }
    const home = command(['/usr/bin/realpath', '-e', '--', GLib.get_home_dir()]);
    const gid = command(['/usr/bin/id', '-g']);
    if (!/^\d+$/.test(gid))
        throw new Error('Could not resolve current user group');
    let legacyPaths = (metadata.legacyPaths ?? []).map(absolutePath);
    if (nativeActive) {
        const waitForNative = request.action === 'prepare' && request.waitForNative === true &&
            uninspectedLegacy && knownNativeUnit(request.serviceName, true);
        const capturedPaths = legacyFolders(stateDir, image, gid, home, waitForNative);
        if (capturedPaths === null)
            return {stateDir, envFile, folders: [], provisioned: false, documentsAvailable: false,
                restartRequired: true, nativeStartRequired: true};
        legacyPaths = [...new Set([...legacyPaths, ...capturedPaths])];
        metadata = {...metadata, legacyCaptured: true, restartRequired: true};
    }
    // Explicit extras replace the requested list, never the captured native folders.
    const extraPaths = [...new Set([...legacyPaths,
        ...(request.extraPaths ?? metadata.extraPaths).map(absolutePath)])];
    const definitions = [
        ['documents', 'Documents', 'DOCUMENTS'],
        ['music', 'Music', 'MUSIC'],
        ['pictures', 'Pictures', 'PICTURES'],
        ['videos', 'Videos', 'VIDEOS'],
        ['templates', 'Templates', 'TEMPLATES'],
    ];
    const folders = [];
    const mounts = new Map();
    let documentsAvailable = false;
    for (const [id, label, type] of definitions) {
        const target = existingDirectory(userDirectory(type), home);
        if (!target)
            continue;
        if (id === 'documents')
            documentsAvailable = true;
        if (mounts.has(target.resolved))
            continue;
        mounts.set(target.resolved, target.path);
        folders.push({id, label, path: target.path, paused: id !== 'documents'});
    }
    for (const path of extraPaths) {
        const target = existingDirectory(path, home);
        if (!target) {
            if (legacyPaths.includes(path))
                throw migrationError('legacy-folder-unavailable');
            continue;
        }
        // Preserve legacy config paths even when they are symlink aliases of an XDG directory.
        if (!Array.from(mounts.values()).includes(target.path))
            mounts.set(`extra:${target.path}`, target.path);
    }
    const forbiddenConfiguredRoots = configuredFolderForbiddenRoots(stateDir, quadletDir);
    for (const path of configuredFolderPaths(stateDir, home)) {
        const target = existingDirectory(path, home);
        if (target && isSafeConfiguredFolder(target, home, forbiddenConfiguredRoots) &&
            !Array.from(mounts.values()).includes(target.path))
            mounts.set(`configured:${target.path}`, target.path);
    }
    const previousEnv = readOwned(envFile);
    const {key, guiPassword} = credentials(previousEnv);
    if (request.action === 'autostart')
        metadata = {...metadata, autostart: request.enabled};
    if (request.action === 'provisioned')
        metadata = {...metadata, provisioned: true};
    metadata = {...metadata, extraPaths, legacyPaths};
    const replacements = {
        UID: String(UID), GID: gid,
        HOSTNAME: quote(GLib.get_host_name()),
        ENVFILE: quote(envFile),
        HOME: quote(home),
        WORKDIR: home.replaceAll('%', '%%'),
        // Volume is a raw colon-separated Quadlet value, NOT a shell argument.
        STATEVOLUME: `${stateDir.replaceAll('%', '%%')}:/var/syncthing/config:rw`,
        FOLDERVOLUMES: [...new Set(mounts.values())].map(path => `Volume=${path.replaceAll('%', '%%')}:${path.replaceAll('%', '%%')}:rw`).join('\n'),
        INSTALL: metadata.autostart ? '\n[Install]\nWantedBy=default.target' : '',
    };
    for (const [name, value] of Object.entries(replacements))
        template = template.replaceAll(`@${name}@`, () => value);
    const environment = `STGUIAPIKEY=${key}\nSTGUIADDRESS=http://127.0.0.1:${request.port}\n` +
        `BLING_GUI_PASSWORD=${guiPassword}\n`;
    const restartRequired = request.action !== 'provisioned' &&
        (metadata.restartRequired === true || nativeActive ||
        previousQuadlet !== template || previousEnv !== environment);
    metadata = {...metadata, restartRequired};
    // Persist the migration snapshot/pending restart before changing runtime configuration.
    writePrivate(metadataFile, `${JSON.stringify(metadata, null, 2)}\n`);
    writePrivate(envFile, environment);
    writePrivate(quadletFile, template);
    removeNativeAutostartLink(request.serviceName, nativeLink);
    return {stateDir, envFile, folders, provisioned: metadata.provisioned, documentsAvailable,
        restartRequired, nativeStartRequired: false};
}

try {
    if (ARGV.length !== 1)
        throw new Error('Expected one JSON deployment request');
    print(JSON.stringify(prepare(JSON.parse(ARGV[0]))));
} catch (error) {
    // Error details may contain parsed credentials; never echo the request, file contents or stack.
    if (error.migrationCode)
        print(JSON.stringify({error: error.migrationCode}));
    printerr(`Sync Folder deployment failed: ${error instanceof SyntaxError ? 'Invalid configuration JSON' : error.message}`);
    System.exit(1);
}
