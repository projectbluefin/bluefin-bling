export type PackageKind = "formula" | "cask";

export type BrewPackage = {
	name: string;
	kind: PackageKind;
	description: string;
};

export type IndexEntry = {
	name: string;
	description: string;
};

export type PackageIndex = {
	formulae: IndexEntry[];
	casks: IndexEntry[];
};

export type BrewOptions = {
	includeFormulae: boolean;
	includeCasks: boolean;
};

const MAX_RESULTS = 60;

/**
 * Homebrew's public API uses `name` for formulae and `token` for casks.
 * Keep only what search needs so the cached index stays small.
 */
export function parseIndex(
	payload: unknown,
	kind: PackageKind,
): IndexEntry[] {
	if (!Array.isArray(payload)) return [];
	const nameKey = kind === "cask" ? "token" : "name";
	const entries: IndexEntry[] = [];

	for (const item of payload) {
		if (!item || typeof item !== "object") continue;
		const record = item as Record<string, unknown>;
		const name = record[nameKey];
		if (typeof name !== "string" || name.length === 0) continue;
		const description =
			typeof record.desc === "string"
				? record.desc
				: Array.isArray(record.name) && typeof record.name[0] === "string"
					? record.name[0]
					: "";
		entries.push({ name, description });
	}

	return entries;
}

/**
 * Match name and description with a bounded result set. Exact names come first,
 * then other name matches, then description-only matches, so the cap never
 * drops the package the user typed. Formulae come before casks at each rank.
 */
export function searchIndex(
	index: PackageIndex,
	query: string,
	options: BrewOptions,
): BrewPackage[] {
	const term = query.trim().toLowerCase();
	if (term.length === 0) return [];

	const find = (entries: IndexEntry[], kind: PackageKind): BrewPackage[] =>
		entries
			.filter(
				(entry) =>
					entry.name.toLowerCase().includes(term) ||
					entry.description.toLowerCase().includes(term),
			)
			.map((entry) => ({ ...entry, kind }));

	const results: BrewPackage[] = [];
	if (options.includeFormulae) results.push(...find(index.formulae, "formula"));
	if (options.includeCasks) results.push(...find(index.casks, "cask"));

	const rank = ({ name }: BrewPackage): number => {
		const lower = name.toLowerCase();
		if (lower === term) return 0;
		return lower.includes(term) ? 1 : 2;
	};
	return results.sort((a, b) => rank(a) - rank(b)).slice(0, MAX_RESULTS);
}

/**
 * Let callers that overlap share one run of `load`. A finished run is
 * forgotten, so a failed one is retried by the next call.
 */
export function shareInFlight<T>(load: () => Promise<T>): () => Promise<T> {
	let pending: Promise<T> | null = null;
	return () => {
		pending ??= load().finally(() => {
			pending = null;
		});
		return pending;
	};
}

/** Install argv for a searched package. Never interpolates a shell string. */
export function installArgs(pkg: BrewPackage): string[] {
	return pkg.kind === "cask"
		? ["install", "--cask", pkg.name]
		: ["install", pkg.name];
}

export function packageUrl(pkg: BrewPackage): string {
	const section = pkg.kind === "cask" ? "cask" : "formula";
	return `https://formulae.brew.sh/${section}/${pkg.name}`;
}
