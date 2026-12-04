#!/usr/bin/env bash
set -euo pipefail

distribution_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
backend_dir="${MAGLANE_BACKEND_REPO:-${MAGPIE_BACKEND_REPO:-$distribution_dir/../maglane-backend}}"

if [[ ! -f "$backend_dir/go.mod" ]]; then
  echo "Clone maglane-backend next to maglane or set MAGLANE_BACKEND_REPO." >&2
  exit 1
fi

cd -- "$backend_dir"
exec go run ./cmd/seed-dev-data "$@"
