// Exercises the pure modules behind the Compass extensions. No engine is
// needed: these modules deliberately avoid importing @vicinae/api.
import {
	installArgs,
	packageUrl,
	parseIndex,
	searchIndex,
} from "../compass-extensions/brew-search/src/brew.ts";
import {
	buildDiscoveryScript,
	parseDistrobox,
	parseDiscoveryOutput,
} from "../compass-extensions/container-terminal/src/discovery.ts";
import {
	expandTemplate,
	shellCommandFor,
	terminalTemplate,
} from "../compass-extensions/container-terminal/src/shell.ts";
import { askProvider, resolveModel, resolveProvider } from "../compass-extensions/ai-command/src/providers.ts";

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
		};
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

	async "ollama-chat"() {
		const calls = [];
		const original = globalThis.fetch;
		const respond = (status, body) => ({
			ok: status < 400,
			status,
			json: async () => body,
			text: async () => JSON.stringify(body),
		});
		let next = respond(200, { message: { content: "hello" } });
		globalThis.fetch = async (url, init) => {
			calls.push({ url, init });
			return next;
		};
		try {
			const prefs = { ollamaBaseUrl: "http://box:11434//" };
			const answer = await askProvider("ollama", prefs, "sys", "hi", "llama3.2");
			next = respond(404, { error: "model 'nope' not found" });
			let failure = "";
			try {
				await askProvider("ollama", {}, "sys", "hi", "nope");
			} catch (error) {
				failure = error.message;
			}
			return {
				answer,
				failure,
				url: calls[0].url,
				defaultUrl: calls[1].url,
				headers: calls[0].init.headers,
				body: JSON.parse(calls[0].init.body),
			};
		} finally {
			globalThis.fetch = original;
		}
	},

	"model-resolution"() {
		const prefs = {
			defaultProvider: "openai",
			defaultModel: "gpt-4o-mini",
		};
		return {
			openai: resolveModel(
				resolveProvider("openai", prefs),
				undefined,
				prefs,
			),
			anthropic: resolveModel(
				resolveProvider("anthropic", prefs),
				undefined,
				prefs,
			),
			ollama: resolveModel(
				resolveProvider("ollama", prefs),
				undefined,
				prefs,
			),
		};
	},
};

if (!scenarios[scenario]) {
	console.error(`unknown scenario: ${scenario}`);
	process.exit(2);
}

console.log(JSON.stringify(await scenarios[scenario]()));
