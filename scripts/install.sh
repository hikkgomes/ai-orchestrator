#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  --help|-h)
    echo 'Usage: scripts/install.sh [--editable]'
    echo 'Install this checkout in its .venv. Use .venv/bin/orch afterwards.'
    exit 0
    ;;
  ''|--editable) ;;
  *) echo "Unknown option: $1" >&2; exit 2 ;;
esac

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_dir="$(cd "$script_dir/.." && pwd)"
cd "$repo_dir"
python3 -m venv .venv
if [[ "${1:-}" == '--editable' ]]; then
  .venv/bin/python -m pip install -e '.[dev]'
else
  .venv/bin/python -m pip install .
fi
.venv/bin/orch doctor
