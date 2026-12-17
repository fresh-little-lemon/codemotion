#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
log_dir=../../data/deepseek-v41-flash-1214/harnesses/build
plan=0
if [[ ${1:-} == --plan ]]; then plan=1; shift; fi
(( $# )) || set -- codex opencode-v2 dsh
declare -A built=()
for cli in "$@"; do
  if [[ $cli == opencode ]]; then cli=opencode-v2; fi
  binary="$cli"
  target=(--target "$cli")
  case $cli in
    codex|dsh) ;;
    opencode-v2) binary=opencode; target=(-f Dockerfile.v2) ;;
    *) echo "unknown target $cli" >&2; exit 2 ;;
  esac
  tag="codemotion:harness-$cli"
  [[ -z ${built[$cli]:-} ]] || continue
  built[$cli]=1
  if (( plan )); then printf '%s %s\n' "$tag" "${target[*]}"; continue; fi
  mkdir -p "$log_dir"
  (
    docker build --network host --pull=false --progress plain "${target[@]}" --tag "$tag" .
    docker image inspect "$tag" --format '{{.Id}}'
    docker run --rm --pull never --network none --entrypoint "$binary" "$tag" --version
    if [[ $cli == opencode-v2 ]]; then docker image tag "$tag" codemotion:harness-opencode; fi
  ) 2>&1 | tee "$log_dir/$(date -u +%Y%m%dT%H%M%SZ)-$cli.log"
done
