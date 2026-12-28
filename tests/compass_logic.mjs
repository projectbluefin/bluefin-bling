// Exercises the pure modules behind the Compass extensions. No engine is
// needed: these modules deliberately avoid importing @vicinae/api.
import {
	installArgs,
	packageUrl,
	parseIndex,
	searchIndex,
	shareInFlight,
} from "../compass-extensions/brew-search/src/brew.ts";
import {
	buildDiscoveryScript,
	parseDistrobox,
	parseDiscoveryOutput,
} from "../compass-extensions/container-terminal/src/discovery.ts";
import {
	expandTemplate,
	launchScript,
	shellCommandFor,
	terminalTemplate,
} from "../compass-extensions/container-terminal/src/shell.ts";

const scenario = process.argv[2];

const scenarios = {
	distrobox() {
		return parseDistrobox(
			[
				"ID                                   | NAME       | STATUS      | IMAGE",
				"------------------------------------- | ---------- | ----------- | -----",
				"3f2a1b9c7d8e                           | fedora-box | Up 2 hours  | quay.io/fedora/fedora-toolbox:41",
				"aabbccddeeff                           | old-box    | Created     | ubuntu:24.04",
			].join("\n"),
		);
	},

	"discovery-output"() {
		const options = {
			enablePodman: true,
			enableDocker: true,
			enableDistrobox: true,
			includeStopped: false,
		};
		const text = [
			"==podman==",
			"abc123\tweb\tnginx\tUp 2 hours\trunning",
			"dead00\told\tnginx\tExited 1 hour ago\texited",
			"==docker==",
			"==distrobox==",
			"ID | NAME | STATUS | IMAGE",
			"3f2a1b9c7d8e | fedora-box | Up 2 hours | quay.io/fedora/fedora-toolbox:41",
		].join("\n");
		return {
			containers: parseDiscoveryOutput(text, options),
			script: buildDiscoveryScript("/tmp/out", options),
			stoppedScript: buildDiscoveryScript("/tmp/out", {
				...options,
				includeStopped: true,
			}),
		};
	},

	async "brew-index-overlap"() {
		let started = 0;
		const finish = [];
		const load = shareInFlight(() => {
			started += 1;
			return new Promise((resolve, reject) => finish.push({ resolve, reject }));
		});
		const overlapping = [load(), load()];
		const startedWhileLoading = started;
		finish[0].reject(new Error("offline"));
		const failed = (await Promise.allSettled(overlapping)).map((r) => r.status);
		const retry = load();
		finish[1]?.resolve("index");
		return { startedWhileLoading, failed, retried: await retry, started };
	},

	"stopped-container"() {
		const container = {
			id: "abc123",
			name: "web",
			image: "nginx",
			status: "Exited",
			state: "exited",
			runtime: "podman",
		};
		const command = shellCommandFor(container, "/bin/sh");
		return {
			command,
			rendered: expandTemplate("ghostty -e {command}", command),
		};
	},

	"brew-cask-only"() {
		const index = {
			formulae: parseIndex([{ name: "other", desc: "unrelated" }], "formula"),
			casks: parseIndex(
				[{ token: "firefox", name: ["Firefox"], desc: "Web browser" }],
				"cask",
			),
		};
		return {
			index,
			results: searchIndex(index, "firefox", {
				includeFormulae: true,
				includeCasks: true,
			}),
		};
	},

	"brew-search-mixed"() {
		const index = {
			formulae: parseIndex(
				[
					{ name: "ripgrep", desc: "Search tool like grep" },
					{ name: "other", desc: "unrelated" },
				],
				"formula",
			),
			casks: parseIndex(
				[{ token: "grep-gui", name: ["Grep GUI"], desc: "Graphical grep" }],
				"cask",
			),
		};
		const both = { includeFormulae: true, includeCasks: true };
		const many = {
			formulae: Array.from({ length: 80 }, (_, i) => ({
				name: `lib${i}`,
				description: "",
			})),
			casks: [],
		};
		return {
			both: searchIndex(index, "  GREP ", both),
			formulaeOnly: searchIndex(index, "grep", { ...both, includeCasks: false }),
			casksOnly: searchIndex(index, "grep", { ...both, includeFormulae: false }),
			empty: searchIndex(index, "   ", both),
			capped: searchIndex(many, "lib", both).length,
			formulaInstall: installArgs({ name: "ripgrep", kind: "formula", description: "" }),
			caskInstall: installArgs({ name: "firefox", kind: "cask", description: "" }),
			formulaUrl: packageUrl({ name: "ripgrep", kind: "formula", description: "" }),
			caskUrl: packageUrl({ name: "firefox", kind: "cask", description: "" }),
		};
	},

	"brew-search-ranking"() {
		const entry = (name, description = "") => ({ name, description });
		const index = {
			formulae: [
				...Array.from({ length: 80 }, (_, i) => entry(`a${i}`, "Tool for git")),
				entry("digit"),
				entry("git", "Version control"),
			],
			casks: [entry("git", "Same name"), entry("git-gui")],
		};
		return searchIndex(index, "Git", {
			includeFormulae: true,
			includeCasks: true,
		});
	},

	"container-open-terminal"() {
		const base = { id: "abc123", name: "web", image: "nginx", status: "Up", state: "running" };
		const quoted = { ...base, id: "a'b" };
		return {
			podman: shellCommandFor({ ...base, runtime: "podman" }, "/bin/bash"),
			docker: shellCommandFor({ ...base, runtime: "docker" }, "  "),
			quoted: shellCommandFor({ ...quoted, runtime: "podman" }, "/bin/sh"),
			distrobox: shellCommandFor(
				{ ...base, name: "fedora-box", runtime: "distrobox" },
				"/bin/sh",
			),
			defaultTemplate: terminalTemplate({}),
			customTemplate: terminalTemplate({
				terminal: "custom",
				customTemplate: undefined,
				customTerminalTemplate: "kitty {command}",
			}),
			appended: expandTemplate("xterm -e", "podman exec -it abc123 /bin/sh"),
		};
	},

	"launch-script"() {
		return {
			ghostty: launchScript("ghostty -e 'podman' exec -it 'a b' '/bin/sh'"),
			kitty: launchScript("kitty 'podman' exec -it 'a b' '/bin/sh'"),
			quoted: launchScript("'/opt/my term/run' 'podman'"),
		};
	},

};

if (!scenarios[scenario]) {
	console.error(`unknown scenario: ${scenario}`);
	process.exit(2);
}

console.log(JSON.stringify(await scenarios[scenario]()));
