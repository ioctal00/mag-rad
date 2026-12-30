# shellcheck shell=bash
# Environment for one isolated cell, used as BASH_ENV by `make ... CELL=<id>`
# and by `master-regimes-infra cell`. Loads the main env file, then the
# optional per-cell overlay, so a cell can use its own Citracer tokens or
# passwords without editing the main file. Never prints values.
case $- in *a*) _cell_allexport=1 ;; *) _cell_allexport= ;; esac
set -a
_cell_main_env="${MASTER_REGIMES_ENV_FILE:-$HOME/.config/master-regimes-infra/env}"
if [[ -f "$_cell_main_env" ]]; then
  # shellcheck disable=SC1090
  . "$_cell_main_env"
fi
if [[ -n "${INFRA_CELL:-}" ]]; then
  _cell_overlay="${MASTER_REGIMES_CELL_ENV_DIR:-$HOME/.config/master-regimes-infra/cells}/${INFRA_CELL}.env"
  if [[ -f "$_cell_overlay" ]]; then
    # shellcheck disable=SC1090
    . "$_cell_overlay"
  fi
fi
[[ -n "$_cell_allexport" ]] || set +a
unset _cell_main_env _cell_overlay _cell_allexport
