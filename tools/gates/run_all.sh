#!/bin/bash -p
# tools/gates/run_all.sh <worktree> [--out FILE] [--stage local|ci] [--only gate,gate]
#                                   [--base REF] [--story ID] [--project NAME]
#
# Runs the T0 gates (lint, types, tests, secrets, licenses, forbidden_source) on a
# worktree and writes the JSON report of docs/contracts/gate-result.md. Exit 0 only if
# every requested gate passed. A missing tool is a failure, never a skip. CI calls this
# script and nothing else for gates.
#
# The gates read HEAD; a tracked file that differs from it is an error. With --only the
# report is partial: it goes to <head>.partial.json and never has passed=true.
# --project says which repository the worktree belongs to.
#
# Environment (everything else the caller has set is dropped, see clean_env.sh):
#   GRITHSTOW_PYTHON    python used for the gates and the tools: an absolute path, or a
#                       name on PATH (default: python3, python on PATH)
#   GRITHSTOW_STATE     state folder; the default report is <state>/gates/<head_sha>.json
#                       (<head_sha>.partial.json with --only)
#   GRITHSTOW_GITLEAKS  absolute path to the gitleaks binary (default: gitleaks on PATH)
#   PYTHONPATH          not seen by python. A run with --only may read license metadata
#                       of packages that are not installed from its absolute folders
#
# Nothing is started from the worktree or from a relative path, by whatever variable or
# link it is named: not as a probe and not to run the gates. The one exception is the
# running factory's own .venv, named by GRITHSTOW_PYTHON, when the worktree is the
# running factory itself: then this script comes from that tree too. Python starts with
# -I and an allow-listed environment, so no PYTHON* variable reaches it.
case $- in
  *p*) ;;
  *)
    POSIXLY_CORRECT=1 # exec cannot be a function of the caller now
    [[ ! -e /proc/$$/exe ]] || exec "/proc/$$/exe" -p -- "${BASH_SOURCE[0]}" "$@"
    exec "$BASH" -p -- "${BASH_SOURCE[0]}" "$@"
    ;;
esac
set -u

stop() {
  echo "run_all.sh: $1" >&2
  exit 2
}

unset -v here # not the caller's exported one
here="${BASH_SOURCE[0]}"
case "$here" in
  [A-Za-z]:* | \\\\*) here="${here//\\//}" ;;
esac
case "$here" in
  */*) here="${here%/*}" ;;
  *) here=. ;;
esac
# shellcheck source=tools/gates/clean_env.sh
. "$here/clean_env.sh" || exit 2

# Builtins only from here to the end of the PATH cleaning.
keep_variables GRITHSTOW_PYTHON GRITHSTOW_STATE GRITHSTOW_GITLEAKS PYTHONPATH ||
  stop "cannot clean the environment"
export -n GRITHSTOW_PYTHON GRITHSTOW_STATE GRITHSTOW_GITLEAKS PYTHONPATH

set_folder "$here" && here="$REPLY" || stop "cannot find its own folder"
set_folder "$here/../.." && factory="$REPLY" || stop "cannot find the factory"

# Nothing of the worktree may be started. It is the argument that is no option and no
# option's value; the list is the one of build_parser in src/grithstow/gates/cli.py.
own=0
value=0
options=1
for arg in "$@"; do
  if [ "$value" -eq 1 ]; then
    value=0
    continue
  fi
  if [ "$options" -eq 1 ]; then
    case "$arg" in
      --out | --stage | --only | --base | --story | --project)
        value=1
        continue
        ;;
      --)
        options=0
        continue
        ;;
      -?*) continue ;;
    esac
  fi
  [ -d "$arg" ] || stop "the worktree is not a folder"
  block_checkout "$arg" || stop "cannot open the worktree"
  [ ! "$arg" -ef "$factory" ] || own=1
done
clean_path || stop "PATH has no usable folder"

# python_works <file>: the program really is a Python that starts.
python_works() {
  /usr/bin/env -i "${child[@]}" "$1" -I -B -c 'import sys' >/dev/null 2>&1
}

# venv_is_real: the factory's .venv is a real folder at exactly <factory>/.venv: not a
# link and not a junction, and its resolved path is itself. A link (or a junction, which
# -L does not report in every bash) would lead the exception into the checkout or out of
# it, so both the folder's own resolution and readlink are compared with its path.
venv_is_real() {
  local _venv="$factory/.venv"
  [ -d "$_venv" ] && [ ! -L "$_venv" ] || return 1
  set_folder "$_venv" && [ "$REPLY" = "$_venv" ] || return 1
  [ -x /usr/bin/readlink ] || return 0
  REPLY="$(/usr/bin/env -i /usr/bin/readlink -f -- "$_venv")" || return 1
  [ "$REPLY" = "$_venv" ]
}

# venv_program_ok <file>: a program of the running factory's .venv that is no way into the
# checkout. Where its links end, it is outside the checkout, or it is a file of .venv
# that no other name links to (a second name may be a tracked program).
venv_program_ok() {
  local _target _links
  _gs_resolve "$1" || return 1
  _target="$REPLY"
  set_folder "${_target%/*}/" || return 1
  if is_below "$REPLY" "$factory/.venv"; then
    [ -f "$_target" ] && [ ! -L "$_target" ] || return 1
    [ -x /usr/bin/stat ] || return 1
    _links="$(/usr/bin/env -i /usr/bin/stat -c %h -- "$_target")" || return 1
    [ "$_links" = 1 ]
  else
    ! is_blocked "$REPLY"
  fi
}

[ -x /usr/bin/env ] || stop "/usr/bin/env is missing"
child=()
while IFS= read -r name; do
  [ -z "${!name+set}" ] || child+=("$name=${!name}")
done < <(compgen -e)

python=""
wanted="${GRITHSTOW_PYTHON:-}"
set_slashes "$wanted"
wanted="$REPLY"
case "$wanted" in
  "")
    for candidate in python3 python; do
      IFS=: read -r -d '' -a entries < <(printf '%s\0' "$PATH")
      for entry in "${entries[@]}"; do
        file="$entry/$candidate"
        [ -f "$file" ] && [ -x "$file" ] || continue
        if ! is_blocked_file "$file" && python_works "$file"; then
          python="$file"
          break 2
        fi
      done
    done
    ;;
  /* | [A-Za-z]:/*)
    if set_folder "${wanted%/*}/" && [ -f "$REPLY/${wanted##*/}" ]; then
      file="$REPLY/${wanted##*/}"
      if ! is_blocked_file "$wanted" && ! is_blocked_file "$file"; then
        python="$file"
      elif [ "$own" -eq 1 ]; then
        venv_is_real && is_below "${file%/*}" "$factory/.venv" &&
          venv_program_ok "$file" && python="$file"
      fi
    fi
    ;;
  */* | *\\*) ;; # a relative path is never used
  *)
    find_program "$wanted" && python="$REPLY"
    ;;
esac
[ -n "$python" ] || stop "no usable python outside the worktree (set GRITHSTOW_PYTHON)"

main="$here/gate_main.py"
if [ -x /usr/bin/cygpath ]; then # the paths native Windows programs understand
  native="$(/usr/bin/env -i /usr/bin/cygpath -m -- "$main" "$python")" ||
    stop "cygpath failed"
  main="${native%%$'\n'*}"
  child+=("GRITHSTOW_PYTHON=${native#*$'\n'}")
else
  child+=("GRITHSTOW_PYTHON=$python")
fi
[ -z "${GRITHSTOW_STATE:-}" ] || child+=("GRITHSTOW_STATE=$GRITHSTOW_STATE")
[ -z "${GRITHSTOW_GITLEAKS:-}" ] || child+=("GRITHSTOW_GITLEAKS=$GRITHSTOW_GITLEAKS")
[ -z "${PYTHONPATH:-}" ] || child+=("GRITHSTOW_CALLER_PYTHONPATH=$PYTHONPATH")

exec /usr/bin/env -i "${child[@]}" "$python" -I -B "$main" "$@"
