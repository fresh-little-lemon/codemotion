#!/usr/bin/env bash
# Keep a single archive for all client versions, sharing identical image layers.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd -P)
root=$(cd "$here/../.." && pwd -P)
images=(codemotion:harness-codex codemotion:harness-opencode codemotion:harness-dsh codemotion:harness-opencode-v2)
action=${1:-}
name=${2:-}
if [[ ! $name =~ ^[[:alnum:]][[:alnum:]_.-]*$ ]]; then
    echo "usage: bash images.sh export|inspect|load <bundle-name>" >&2
    exit 2
fi
directory="$root/env/harnesses/$name"
archive="$directory/clients.tar.zst"
umask 077

case $action in
    export)
        docker image inspect --format '{{.Id}}' "${images[@]}" >/dev/null
        [[ "$(docker image inspect --format '{{.Id}}' codemotion:harness-opencode)" == "$(docker image inspect --format '{{.Id}}' codemotion:harness-opencode-v2)" ]] ||
            { echo "OpenCode must point to the v2 image" >&2; exit 1; }
        mkdir -p "$root/env/harnesses"
        mkdir "$directory"
        for t in "${images[@]}"; do
            printf '%s %s\n' "$t" "$(docker image inspect --format '{{.Id}}' "$t")" >> "$directory/images.txt"
        done
        docker image save "${images[@]}" | zstd -T3 -3 -q -o "$archive.part"
        mv -- "$archive.part" "$archive"
        du -h "$archive"
        ;;
    inspect)
        cat "$directory/images.txt"
        mapfile -t recorded < <(cut -d " " -f 1 "$directory/images.txt")
        zstd -dc -- "$archive" | tar -xOf - manifest.json | python3 -c '
import json, sys
rows=json.load(sys.stdin)
tags=sorted(name for row in rows for name in (row.get("RepoTags") or []))
if tags!=sorted(sys.argv[1:]):
    raise SystemExit("Unexpected archive tags: "+str(tags))
print("archive tags",tags,"unique layers",len({p for row in rows for p in row["Layers"]}))' "${recorded[@]}"
        ;;
    load)
        main=$(awk '$1=="codemotion:harness-opencode"{print $2}' "$directory/images.txt")
        v2=$(awk '$1=="codemotion:harness-opencode-v2"{print $2}' "$directory/images.txt")
        [[ -n "$main" && "$main" == "$v2" ]] ||
            { echo "Only bundles with OpenCode v2 as the default can be imported" >&2; exit 1; }
        while read -r t id; do
            [[ "$t" =~ ^codemotion:harness-(codex|opencode|dsh|opencode-v2)$ && "$id" =~ ^sha256:[0-9a-f]{64}$ ]]
            current=$(docker image inspect --format '{{.Id}}' "$t" 2>/dev/null || true)
            if [[ -n "$current" && "$current" != "$id" ]]; then
                echo "existing $t points to a different image, preserve its version before loading" >&2
                exit 1
            fi
        done < "$directory/images.txt"
        zstd -dc -- "$archive" | docker image load
        while read -r t id; do
            [[ "$(docker image inspect --format '{{.Id}}' "$t")" == "$id" ]]
        done < "$directory/images.txt"
        ;;
    *)
        echo "usage: bash images.sh export|inspect|load <bundle-name>" >&2
        exit 2
        ;;
esac
