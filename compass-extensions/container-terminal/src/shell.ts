import type { Container } from "./discovery.js";

export type TerminalPrefs = {
	terminal?: string;
	customTerminalTemplate?: string;
	containerShell?: string;
};

const GHOSTTY_APP_ID = "com.mitchellh.ghostty";

/** Single-quote a word for POSIX shells, including embedded quotes. */
export function shellQuote(word: string): string {
	return `'${word.replace(/'/g, "'\\''")}'`;
}

/**
 * Build the command that opens a shell in the chosen container. A stopped
 * container is a compound command: it must be handed to the terminal as one
 * argument, otherwise the outer shell splits on `&&` and only the start runs.
 */
export function shellCommandFor(container: Container, shell: string): string {
	const bin = shellQuote(container.runtime);

	if (container.runtime === "distrobox") {
		return `distrobox enter ${shellQuote(container.name)}`;
	}

	const target = shellQuote(container.id);
	const shellBin = shellQuote(shell.trim() || "/bin/sh");
	const exec = `${bin} exec -it ${target} ${shellBin}`;

	return container.state === "running"
		? exec
		: `/bin/sh -c ${shellQuote(`${bin} start ${target} && ${exec}`)}`;
}

/** Resolve the user's terminal preference to a {command} template. */
export function terminalTemplate(prefs: TerminalPrefs): string {
	const chosen = prefs.terminal || "ghostty -e {command}";
	if (chosen === "custom") {
		return prefs.customTerminalTemplate || "ghostty -e {command}";
	}
	return chosen;
}

/** Expand {command} in a terminal template into a complete shell command. */
export function expandTemplate(template: string, command: string): string {
	const rendered = template.includes("{command}")
		? template.split("{command}").join(command)
		: `${template} ${command}`;
	return rendered.trim();
}

/**
 * Build the wrapper that detaches the chosen terminal. `setsid -f` succeeds
 * even when the program does not exist, so a missing terminal is looked up
 * first and reported in the helper window. Ghostty installed as a Flatpak has
 * no `ghostty` command on the host, so that choice falls back to the Flatpak.
 * A template that starts with anything but a plain word is not checked.
 */
export function launchScript(full: string): string {
	const lines = ["#!/bin/sh", 'rm -f "$0"'];
	const program = /^[\w@%+./-]+(?=\s|$)/.exec(full)?.[0];
	if (program) {
		lines.push(`if ! command -v ${program} >/dev/null 2>&1; then`);
		if (program === "ghostty") {
			const rest = full.slice(program.length);
			lines.push(
				`\tif flatpak info ${GHOSTTY_APP_ID} >/dev/null 2>&1; then`,
				`\t\tsetsid -f flatpak run ${GHOSTTY_APP_ID}${rest} >/dev/null 2>&1`,
				"\t\texit",
				"\tfi",
			);
		}
		lines.push(
			`\tprintf '%s\\n' '${program} is not installed. Choose another terminal in the extension preferences.' 'Press Enter to close.'`,
			"\tread -r _",
			"\texit 1",
			"fi",
		);
	}
	lines.push(`setsid -f ${full} >/dev/null 2>&1`);
	return `${lines.join("\n")}\n`;
}
