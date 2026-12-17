#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
log_dir=../../data/deepseek-v41-flash-1214/harnesses/build
mkdir -p "$log_dir"
(( $# )) || set -- codex opencode opencode-v2 dsh
for cli in "$@"; do
  binary="$cli"
  target=(--target "$cli")
  case $cli in
    codex|opencode|dsh) ;;
    opencode-v2) binary=opencode; target=(-f Dockerfile.v2) ;;
    *) echo "unknown target $cli" >&2; exit 2 ;;
  esac
  tag="codemotion:harness-$cli"
  (
    docker build --network host --pull=false --progress plain "${target[@]}" --tag "$tag" .
    docker image inspect "$tag" --format '{{.Id}}'
    docker run --rm --pull never --network none --entrypoint "$binary" "$tag" --version
  ) 2>&1 | tee "$log_dir/$(date -u +%Y%m%dT%H%M%SZ)-$cli.log"
done
