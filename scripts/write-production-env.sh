#!/bin/sh
set -eu

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
    echo "Usage: scripts/write-production-env.sh <target-env-file>" >&2
    exit 1
fi

target=$1
target_dir=$(dirname "$target")
if [ ! -d "$target_dir" ]; then
    echo "Target directory does not exist: $target_dir" >&2
    exit 1
fi

umask 077
tmp=$(mktemp "$target_dir/.env.tmp.XXXXXX")
trap 'rm -f "$tmp"' EXIT

cat > "$tmp"

if ! grep -q '[^[:space:]]' "$tmp"; then
    echo "Refusing to write empty production environment file" >&2
    exit 1
fi

# Validate the effective (last) PUBLIC_BASE_URL assignment without printing any value.
if ! awk '
    {
        line = $0
        sub(/\r$/, "", line)
        if (line ~ /^[[:space:]]*#/ || line ~ /^[[:space:]]*$/) {
            next
        }
        if (line ~ /^[[:space:]]*PUBLIC_BASE_URL[[:space:]]*=/) {
            val = line
            sub(/^[[:space:]]*PUBLIC_BASE_URL[[:space:]]*=[[:space:]]*/, "", val)
            sub(/[[:space:]]+$/, "", val)
            if (length(val) >= 2 && ((substr(val, 1, 1) == "\"" && substr(val, length(val), 1) == "\"") || (substr(val, 1, 1) == "'"'"'" && substr(val, length(val), 1) == "'"'"'"))) {
                val = substr(val, 2, length(val) - 2)
            }
            seen = 1
            last = val
        }
    }
    END {
        if (!seen) {
            exit 1
        }
        if (last !~ /^https?:\/\/[^[:space:]\/?#]+/) {
            exit 2
        }
    }
' "$tmp"; then
    echo "Refusing to write production environment file: PUBLIC_BASE_URL is missing or not an HTTP(S) origin" >&2
    exit 1
fi

chmod 600 "$tmp"
mv -f "$tmp" "$target"
trap - EXIT
