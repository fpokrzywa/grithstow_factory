# tools/gates/clean_env.sh: sourced by run_all.sh, the lane scripts and install.sh.
#
# What these scripts have in common: until the caller's environment and PATH are clean
# they use shell builtins only, so no program of a checkout runs, and no program at all
# runs with the host's credentials. Each script starts with the same few lines, which
# restart the running bash without the caller's BASH_ENV, exported functions and shell
# options (-p); they cannot live here. Then, in this order:
#
#   keep_variables [NAME...]    unsets every exported variable that is neither in
#                               _gs_system_variables nor named here
#   block_checkout <dir>        nothing in this folder, or in the checkout it is part of,
#                               may be run from now on
#   clean_path                  removes relative, missing and blocked entries from PATH
#
# and, with a clean PATH:
#
#   find_program <name>         REPLY = its absolute path on the cleaned PATH
#   is_blocked_file <file>      true for a file that is, or links to, something blocked
#   set_folder <dir>            REPLY = the folder as an absolute path, links resolved
#   set_slashes <path>          REPLY = a Windows path with / instead of \
#   is_below <folder> <root>... true for an absolute folder that is, or is below, a root
#
# Programs of the operating system that the scripts themselves need are called by their
# full path (/usr/bin/env, ...), never through PATH.

# A variable of the caller with one of these names must not stay exported.
unset -v CDPATH _gs_system_variables _gs_blocked _gs_clear

# Needed to start a program at all, and where the profile is. No credential is among
# them. The same names as src/grithstow/gates/environment.py; that file says why.
_gs_system_variables=" PATH \
SYSTEMROOT WINDIR SYSTEMDRIVE COMSPEC PATHEXT \
PROGRAMFILES PROGRAMFILES(X86) PROGRAMW6432 PROGRAMDATA \
OS PROCESSOR_ARCHITECTURE NUMBER_OF_PROCESSORS \
TEMP TMP TMPDIR LANG LC_ALL LC_CTYPE TZ \
HOME USERPROFILE HOMEDRIVE HOMEPATH APPDATA LOCALAPPDATA XDG_CACHE_HOME "

_gs_blocked=()
declare -A _gs_clear=() # folders known not to be blocked

keep_variables() {
  local _gs_name _gs_extra=" $* " _gs_listed=0
  export NoDefaultCurrentDirectoryInExePath=1
  while IFS= read -r _gs_name; do
    if [ "$_gs_name" = NoDefaultCurrentDirectoryInExePath ]; then
      _gs_listed=1
      continue
    fi
    case "$_gs_system_variables" in
      *" ${_gs_name^^} "*) continue ;;
    esac
    case "$_gs_extra" in
      *" $_gs_name "*) continue ;;
    esac
    case "$_gs_name" in
      PWD | OLDPWD) export -n PWD OLDPWD ;; # the shell's own, only not exported
      *) unset -v "$_gs_name" 2>/dev/null || export -n "${_gs_name?}" ;;
    esac
  done < <(compgen -e)
  # Not listed means compgen failed, and then nothing was unset.
  [ "$_gs_listed" -eq 1 ]
}

set_slashes() {
  REPLY="$1"
  case "$1" in
    [A-Za-z]:* | \\\\*) REPLY="${1//\\//}" ;;
  esac
}

set_folder() {
  local _gs_here="$PWD"
  set_slashes "$1"
  case "$REPLY" in
    /* | [A-Za-z]:/*) ;;
    *) REPLY="./$REPLY" ;; # never an option, and never "-" (the previous folder)
  esac
  cd -P -- "$REPLY" 2>/dev/null || return 1
  REPLY="$PWD"
  cd -- "$_gs_here" 2>/dev/null || return 1
}

block_checkout() {
  local _gs_folder
  set_folder "$1" || return 1
  _gs_folder="$REPLY"
  _gs_clear=()
  _gs_blocked+=("$_gs_folder")
  while [ -n "$_gs_folder" ] && [ "$_gs_folder" != / ]; do
    if [ -e "$_gs_folder/.git" ]; then
      [ "$_gs_folder" = "$REPLY" ] || _gs_blocked+=("$_gs_folder")
      return 0
    fi
    case "$_gs_folder" in
      */*) _gs_folder="${_gs_folder%/*}" ;;
      *) return 0 ;;
    esac
  done
}

# Folders are compared as files (-ef), so another spelling of the same folder (letter
# case, a short name, a second mount) does not get past.
is_below() {
  local _gs_folder="$1" _gs_item
  shift
  while [ "$#" -gt 0 ]; do
    for _gs_item in "$@"; do
      [ "$_gs_folder" -ef "$_gs_item" ] && return 0
    done
    case "$_gs_folder" in
      / | "") return 1 ;;
      */*) _gs_folder="${_gs_folder%/*}" ;;
      *) return 1 ;;
    esac
    _gs_folder="${_gs_folder:-/}"
  done
  return 1
}

is_blocked() {
  local _gs_walk="${1:-/}" _gs_item _gs_seen=()
  while [ -z "${_gs_clear[$_gs_walk]+known}" ]; do
    for _gs_item in "${_gs_blocked[@]+"${_gs_blocked[@]}"}"; do
      [ "$_gs_walk" -ef "$_gs_item" ] && return 0
    done
    _gs_seen+=("$_gs_walk")
    case "$_gs_walk" in
      /?* | [A-Za-z]:/*) _gs_walk="${_gs_walk%/*}" ;;
      *) break ;;
    esac
    _gs_walk="${_gs_walk:-/}"
  done
  for _gs_item in "${_gs_seen[@]+"${_gs_seen[@]}"}"; do
    _gs_clear["$_gs_item"]=1
  done
  return 1
}

clean_path() {
  local _gs_entry _gs_clean="" _gs_here="$PWD" _gs_logical IFS=:
  set -f
  for _gs_entry in $PATH; do
    case "$_gs_entry" in
      /*) ;;
      *) continue ;;
    esac
    cd -L -- "$_gs_entry" 2>/dev/null || continue
    _gs_logical="$PWD"
    cd -P -- "$_gs_entry" 2>/dev/null || continue
    if is_blocked "$_gs_logical"; then continue; fi
    if [ "$PWD" != "$_gs_logical" ] && is_blocked "$PWD"; then continue; fi
    _gs_clean="${_gs_clean:+$_gs_clean:}$_gs_entry"
  done
  set +f
  cd -- "$_gs_here" 2>/dev/null || return 1
  [ -n "$_gs_clean" ] || return 1
  export PATH="$_gs_clean"
  hash -r
}

# _gs_resolve <absolute file>: REPLY = the file its links end at.
_gs_resolve() {
  REPLY="$1"
  [ -L "$1" ] || return 0
  [ -x /usr/bin/readlink ] || return 1
  REPLY="$(/usr/bin/env -i /usr/bin/readlink -f -- "$1")" || return 1
  [ -n "$REPLY" ]
}

is_blocked_file() {
  local _gs_file="$1"
  is_blocked "${_gs_file%/*}" && return 0 # an empty folder is /
  set_folder "${_gs_file%/*}/" || return 0
  is_blocked "$REPLY" && return 0
  _gs_resolve "$_gs_file" || return 0
  _gs_file="$REPLY"
  set_folder "${_gs_file%/*}/" || return 0
  is_blocked "$REPLY"
}

find_program() {
  local _gs_entry _gs_file IFS=:
  set -f
  for _gs_entry in $PATH; do
    _gs_file="$_gs_entry/$1"
    if [ -f "$_gs_file" ] && [ -x "$_gs_file" ] && ! is_blocked_file "$_gs_file"; then
      set +f
      REPLY="$_gs_file"
      return 0
    fi
  done
  set +f
  return 1
}
