#!/bin/bash -p
# tools/lanes/codex.sh <worktree> <ticket-file>
#
# Codex worker lane. Runs `codex exec` inside <worktree> with the ticket prompt on stdin
# (never on argv: docs/contracts/run.md). The tier comes from GRITHSTOW_TIER (default
# T3); the model is always passed with an explicit -m, read from config/routing.yaml.
# T4 adds high reasoning effort.
#
# Safety rules, none of which can be relaxed from the environment:
#   - the sandbox is workspace-write or read-only, never wider (GRITHSTOW_LANE_SANDBOX
#     may only pick between those two);
#   - the user's Codex config is ignored, so no plugin runs outside the sandbox;
#   - the child gets an allow-listed environment (lane_env.sh): its own login from
#     CODEX_HOME or the profile, and no key, token or agent socket (AGENTS.md rule 5);
#   - the environment and PATH are cleaned with shell builtins before any program runs;
#   - codex is started from PATH by absolute path, never from the worktree;
#   - on Windows the elevated sandbox is kept explicitly.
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
  echo "codex.sh: $1" >&2
  exit 2
}

unset -v lane_here # not the caller's exported one
lane_here="${BASH_SOURCE[0]}"
case "$lane_here" in
  [A-Za-z]:* | \\\\*) lane_here="${lane_here//\\//}" ;;
esac
case "$lane_here" in
  */*) lane_here="${lane_here%/*}" ;;
  *) lane_here=. ;;
esac
# shellcheck source=tools/lanes/lane_env.sh
. "$lane_here/lane_env.sh" || exit 2
lane_variables GRITHSTOW_TIER GRITHSTOW_LANE_SANDBOX ||
  stop "cannot build the lane environment"
export -n GRITHSTOW_TIER GRITHSTOW_LANE_SANDBOX

[ "$#" -eq 2 ] || stop "usage: codex.sh <worktree> <ticket-file>"
worktree="$1"
ticket="$2"
[ -d "$worktree" ] || stop "worktree not found: $worktree"
[ -f "$ticket" ] || stop "ticket file not found: $ticket"
lane_path "$worktree" || stop "cannot build the lane environment"

tier="${GRITHSTOW_TIER:-T3}"
case "$tier" in
  T2 | T3 | T4) ;;
  *) stop "GRITHSTOW_TIER must be T2, T3 or T4" ;;
esac
lane_routing "$tier" codex || stop "no codex model for $tier in config/routing.yaml"
model="$REPLY"

sandbox="${GRITHSTOW_LANE_SANDBOX:-workspace-write}"
case "$sandbox" in
  workspace-write | read-only) ;;
  *) stop "GRITHSTOW_LANE_SANDBOX must be workspace-write or read-only" ;;
esac

lane_program codex || stop "codex is not on PATH outside the worktree"

args=(exec --ignore-user-config --ignore-rules --sandbox "$sandbox" -C "$worktree" -m "$model")
if [ "$tier" = "T4" ]; then
  lane_routing T4 codex_reasoning || REPLY=high
  args+=(-c "model_reasoning_effort=$REPLY")
fi
if lane_on_windows; then
  args+=(-c 'windows.sandbox="elevated"')
fi
args+=(-)

exec /usr/bin/env "${lane_drop[@]}" "$program" "${args[@]}" <"$ticket"
