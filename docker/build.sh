#!/bin/sh
# Build the image with local checkouts of aimm-webui, aimm-configure and aimm-mcp, to try a change
# of theirs that is not on PyPI yet (aimm-core is always this checkout; with the released packages,
# plain `docker build -t aimm .` does).
#
#   docker/build.sh [docker build options, e.g. -t aimm]
#
# The checkouts are the folders next to this repository, ../aimm-webui, ../aimm-configure and
# ../aimm-mcp, or the folders AIMM_WEBUI_SRC, AIMM_CONFIGURE_SRC and AIMM_MCP_SRC name. Each goes in
# as the files git tracks there (committed or not), not its virtualenv or caches.
set -eu

here=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

export_tree() {  # export_tree <checkout> <name>: the tracked files of a checkout, as they are
    src=$(cd "$1" && pwd)
    mkdir -p "$tmp/$2"
    (cd "$src" && git ls-files -z --cached --others --exclude-standard | xargs -0 tar cf -) |
        (cd "$tmp/$2" && tar xf -)
    echo "$2: $src ($(git -C "$src" rev-parse --short HEAD) $(git -C "$src" branch --show-current))"
}

export_tree "${AIMM_WEBUI_SRC:-$here/../aimm-webui}" aimm-webui
export_tree "${AIMM_CONFIGURE_SRC:-$here/../aimm-configure}" aimm-configure
export_tree "${AIMM_MCP_SRC:-$here/../aimm-mcp}" aimm-mcp

exec docker build \
    --build-context aimm-webui="$tmp/aimm-webui" \
    --build-context aimm-configure="$tmp/aimm-configure" \
    --build-context aimm-mcp="$tmp/aimm-mcp" \
    "$@" "$here"
