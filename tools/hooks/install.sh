#!/bin/bash -p
# tools/hooks/install.sh --project <owner/repo> [--force] [<repo>]
#
# Installs tools/hooks/pre-push into the repository's hooks folder (the common git
# folder, so linked worktrees are covered) and records next to it which project the
# repository belongs to. The hook pushes to that project's GitHub repository and to no
# other, so the record is a statement of the host, never something read from the tree.
# The host runs this once, before the first agent-made push. It copies the file; it does
# not change git configuration.
#
# Refused, with nothing written: no project or an unknown one; a hook that differs or a
# record that names another project (--force replaces them); a hooks folder that is not
# the common git folder's own, because core.hooksPath or a link points elsewhere.
case $- in
  *p*) ;;
  *)
    POSIXLY_CORRECT=1 # exec cannot be a function of the caller now
    [[ ! -e /proc/$$/exe ]] || exec "/proc/$$/exe" -p -- "${BASH_SOURCE[0]}" "$@"
    exec "$BASH" -p -- "${BASH_SOURCE[0]}" "$@"
    ;;
esac
set -eu

stop() {
  echo "install.sh: $1" >&2
  exit "${2:-1}"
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
. "$here/../gates/clean_env.sh"
keep_variables || stop "cannot clean the environment"
set_folder "$here" || stop "cannot find its own folder"
here="$REPLY"

usage="usage: install.sh --project <owner/repo> [--force] [<repo>]"
force=0
project=""
repo=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --force) force=1 ;;
    --project)
      [ "$#" -ge 2 ] || stop "$usage" 2
      project="$2"
      shift
      ;;
    --project=*) project="${1#--project=}" ;;
    -*) stop "$usage" 2 ;;
    *)
      [ -z "$repo" ] || stop "$usage" 2
      repo="$1"
      ;;
  esac
  shift
done
case "$project" in
  fpokrzywa/grithstow_factory | fpokrzywa/linnake) ;;
  "") stop "--project is required; $usage" 2 ;;
  *) stop "unknown project; known: fpokrzywa/grithstow_factory, fpokrzywa/linnake" 2 ;;
esac

set_folder "${repo:-.}" || stop "repository folder not found"
repo="$REPLY"
block_checkout "$repo" || stop "cannot open the repository folder"
clean_path || stop "PATH has no usable folder"
find_program git || stop "git is not on PATH outside the repository"
git="$REPLY"

# system <program> ...: a program of the operating system, with nothing of the caller's.
system() {
  /usr/bin/env -i PATH=/usr/bin:/bin "$@"
}

source_hook="$here/pre-push"
[ -f "$source_hook" ] || stop "its own pre-push is missing"
common="$("$git" -C "$repo" rev-parse --path-format=absolute --git-common-dir)" ||
  stop "not a git repository"
hooks="$("$git" -C "$repo" rev-parse --path-format=absolute --git-path hooks)" ||
  stop "not a git repository"
set_folder "$common" || stop "cannot open the common git folder"
common="$REPLY"
set_slashes "$hooks"
hooks="$REPLY"
elsewhere="git does not use $common/hooks (core.hooksPath or a link); nothing installed"
[ "${hooks##*/}" = hooks ] && [ ! -L "$common/hooks" ] || stop "$elsewhere"
set_folder "${hooks%/*}/" && [ "$REPLY" -ef "$common" ] || stop "$elsewhere"
[ -d "$common/hooks" ] || system mkdir -p -- "$common/hooks"
hooks="$common/hooks"
target="$hooks/pre-push"
record="$hooks/grithstow-project"

if [ -L "$target" ] || [ -L "$record" ]; then
  stop "$target or its project record is a link"
fi
if [ -e "$target" ] && [ "$force" -ne 1 ] && ! system cmp -s -- "$source_hook" "$target"; then
  stop "$target already exists and differs; rerun with --force to replace it"
fi
if [ -e "$record" ] && [ "$force" -ne 1 ] &&
  ! printf '%s\n' "$project" | system cmp -s -- - "$record"; then
  stop "$record names another project; rerun with --force to replace it"
fi

# The record first: a hook without one refuses every remote URL.
printf '%s\n' "$project" >"$record.new"
system mv -f -- "$record.new" "$record"
system install -m 0755 -- "$source_hook" "$target"
echo "installed pre-push guard for $project at $target"
