# tools/lanes/lane_env.sh: sourced by codex.sh and spark.sh.
#
# Builds what a worker CLI may see. Nothing else of the host environment reaches it: no
# API key, no GitHub or cloud token, no ssh-agent socket, no proxy URL, no variable that
# steers node, python or git. And nothing runs before that: the two functions are called
# in this order, with builtins only (tools/gates/clean_env.sh) and no program in between,
# so no helper, from the worktree or elsewhere, ever sees the host environment.
#
#   lane_variables [NAME...]    unsets every exported variable not allowed below; the
#                               extra names are kept
#   lane_path <worktree>        cleans PATH (no relative entry, nothing of the worktree)
#                               and fills the array lane_drop with `-u NAME` for what the
#                               shell cannot unset (a name that is not an identifier)
#
#   lane_program <name>         fills program with its absolute path on the cleaned PATH;
#                               fails when there is none
#   lane_routing <tier> <key>   fills REPLY with a value of config/routing.yaml
#   lane_on_windows             true under Git Bash
#
# Start the child with: /usr/bin/env "${lane_drop[@]}" "$program" ...
# Only names go on the command line of env, never a value: a token stays in the
# environment.

# shellcheck source=tools/gates/clean_env.sh
. "${lane_here:?}/../gates/clean_env.sh" || exit 2

unset -v lane_allowed lane_drop program # not the caller's exported ones
lane_allowed=(TERM USERNAME USER LOGNAME CODEX_HOME)
# Besides _gs_system_variables:
#   TERM                        terminal type
#   USERNAME, USER, LOGNAME     the Windows sandbox needs the account name
#   CODEX_HOME                  the CLI's own login files when not in the profile
lane_drop=()
program=""

lane_variables() {
  keep_variables "${lane_allowed[@]}" "$@"
}

lane_path() {
  local _gs_entry _gs_name _gs_listed=0
  block_checkout "$1" || return 1
  clean_path || return 1
  [ -x /usr/bin/env ] || return 1
  lane_drop=()
  while IFS= read -r -d '' _gs_entry; do
    _gs_name="${_gs_entry%%=*}"
    case "$_gs_name" in
      NoDefaultCurrentDirectoryInExePath) _gs_listed=1 ;;
      "" | [0-9]* | *[!A-Za-z0-9_]*)
        case "$_gs_system_variables" in
          *" ${_gs_name^^} "*) ;;
          *) [ -z "$_gs_name" ] || lane_drop+=(-u "$_gs_name") ;;
        esac
        ;;
    esac
  done < <(/usr/bin/env -0)
  # Not listed means env failed, and then nothing would be dropped.
  [ "$_gs_listed" -eq 1 ]
}

lane_program() {
  find_program "$1" || return 1
  program="$REPLY"
}

# Reads lines like `  T3: {claude: sonnet, codex: gpt-6.2-sol}`.
lane_routing() {
  local _gs_line _gs_pattern="^  $1: *\{.*[{ ,]$2: *([^,}# ]+)"
  REPLY=""
  while IFS= read -r _gs_line || [ -n "$_gs_line" ]; do
    _gs_line="${_gs_line%$'\r'}"
    if [[ $_gs_line =~ $_gs_pattern ]]; then
      REPLY="${BASH_REMATCH[1]}"
      return 0
    fi
  done <"$lane_here/../../config/routing.yaml"
  return 1
}

lane_on_windows() {
  [ -x /usr/bin/cygpath ]
}
