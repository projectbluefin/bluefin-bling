#!/usr/bin/env bash
# Print the next release tag: YY.MM.N
#
# YY.MM is the calendar slot, matching the Bluefin image dates. N is the
# sequence within that month and starts at 0, so the first release in a month
# is 26.12.0. Set NEXT_VERSION_SLOT to pin the slot in tests.
set -euo pipefail

if [ "$#" -ne 0 ]; then
	echo "next-version: no arguments accepted" >&2
	exit 2
fi

slot="${NEXT_VERSION_SLOT:-$(date +%y.%m)}"
if [[ ! "$slot" =~ ^[0-9]{2}\.[0-9]{2}$ ]]; then
	echo "next-version: invalid slot '$slot' (expected YY.MM)" >&2
	exit 1
fi

# The slot's dot is a literal in the pattern below, not a wildcard.
slot_pattern="${slot//./\\.}"
highest="$(
	git tag --list "${slot}.*" |
		grep -E "^${slot_pattern}\.[0-9]+$" |
		sed -E "s/^${slot_pattern}\.([0-9]+)$/\1/" |
		sort -n |
		tail -1 ||
		true
)"

next=$((${highest:--1} + 1))
version="${slot}.${next}"

if git rev-parse -q --verify "refs/tags/${version}" >/dev/null; then
	echo "next-version: ${version} is already tagged" >&2
	exit 1
fi

printf '%s\n' "${version}"
