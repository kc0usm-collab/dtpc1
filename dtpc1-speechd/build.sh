#!/bin/sh
# Make dist/dtpc1-speechd: the module, its 16 configuration files, the Nix
# package, and a real copy of the card from the Linda add-on, so the folder
# stands on its own (it can be copied into /etc/nixos and built from there).
set -eu
here=$(cd "$(dirname "$0")" && pwd)
out="$here/../dist/dtpc1-speechd"
if [ -e "$out" ]; then
    echo "$out already exists; move it away first" >&2
    exit 1
fi
mkdir -p "$out/modules"
cp "$here/sd_dtpc1" "$here/package.nix" "$here/speechd-addmodule.txt" "$out/"
cp "$here"/modules/*.conf "$out/modules/"
cp -rL "$here/_dtpc1" "$out/_dtpc1"
find "$out" -name __pycache__ -type d -prune -exec rm -r {} +
echo "made $out"
