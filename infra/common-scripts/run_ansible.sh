#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
ANSIBLE_DIR="$REPO_ROOT/ansible"

mkdir -p \
  "$REPO_ROOT/.ansible/tmp/local" \
  "$REPO_ROOT/.ansible/tmp/remote" \
  "$REPO_ROOT/.ansible/collections"

# Topology selection. Without INFRA_CELL this is the main topology
# (ansible/inventory/generated.json + ansible/group_vars/all.yml). With
# INFRA_CELL=<id> every input comes from local/cells/<id>/. Inputs of the
# other kind are refused here and again by playbooks/infra-guard.yml.
if [[ -n "${INFRA_CELL:-}" ]]; then
  if [[ ! "$INFRA_CELL" =~ ^[a-z][a-z0-9-]{1,30}$ ]]; then
    echo "run_ansible: invalid INFRA_CELL=$INFRA_CELL" >&2
    exit 2
  fi
  CELL_DIR="$REPO_ROOT/local/cells/$INFRA_CELL"
  if ! python3 - "$CELL_DIR/cell.json" "$INFRA_CELL" <<'PY'
import json
import sys
from pathlib import Path

path, cell_id = Path(sys.argv[1]), sys.argv[2]
document = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
sys.exit(0 if document.get("cell_id") == cell_id else 1)
PY
  then
    echo "run_ansible: $CELL_DIR/cell.json does not describe cell $INFRA_CELL; run make cell-render CELL=$INFRA_CELL" >&2
    exit 2
  fi
  for required in "$CELL_DIR/ansible/inventory.json" "$CELL_DIR/ansible/group_vars/all.yml"; do
    if [[ ! -f "$required" ]]; then
      echo "run_ansible: missing $required; run make cell-render and make cell-inventory CELL=$INFRA_CELL" >&2
      exit 2
    fi
  done
  # shellcheck disable=SC1091
  . "$SCRIPT_DIR/cell_bash_env.sh"
  export ANSIBLE_INVENTORY="$CELL_DIR/ansible/inventory.json"
  export INFRA_GROUP_VARS_FILE="$CELL_DIR/ansible/group_vars/all.yml"
  export INFRA_CELL
else
  if [[ -n "${ANSIBLE_INVENTORY:-}" || -n "${INFRA_GROUP_VARS_FILE:-}" ]]; then
    echo "run_ansible: ANSIBLE_INVENTORY/INFRA_GROUP_VARS_FILE are set without INFRA_CELL; unset them or use INFRA_CELL=<id>" >&2
    exit 2
  fi
  for argument in "$@"; do
    if [[ "$argument" == *local/cells/* ]]; then
      echo "run_ansible: cell paths need INFRA_CELL=<id> (make ... CELL=<id>)" >&2
      exit 2
    fi
  done
fi

export ANSIBLE_CONFIG="${ANSIBLE_CONFIG:-$ANSIBLE_DIR/ansible.cfg}"
export ANSIBLE_HOME="${ANSIBLE_HOME:-$REPO_ROOT/.ansible}"
export ANSIBLE_LOCAL_TEMP="${ANSIBLE_LOCAL_TEMP:-$REPO_ROOT/.ansible/tmp/local}"
export ANSIBLE_REMOTE_TEMP="${ANSIBLE_REMOTE_TEMP:-$REPO_ROOT/.ansible/tmp/remote}"
export ANSIBLE_COLLECTIONS_PATH="${ANSIBLE_COLLECTIONS_PATH:-$REPO_ROOT/.ansible/collections:/usr/share/ansible/collections:$HOME/.ansible/collections}"

cd "$ANSIBLE_DIR"
exec "${ANSIBLE_PYTHON:-/usr/bin/python3}" "$SCRIPT_DIR/ansible_shim.py" "$@"
