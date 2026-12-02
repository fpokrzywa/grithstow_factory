#!/bin/bash -p
# tools/lanes/spark.sh <worktree> <task-file>
#
# Spark lane (T1). Runs the Codex CLI pointed at the Spark's OpenAI-compatible SGLang
# endpoint. GRITHSTOW_SPARK_URL is the endpoint's /v1 base URL; GRITHSTOW_SPARK_TOKEN,
# if set, is the bearer token (it travels in the environment and in a curl config on
# stdin, never on argv). The model comes from config/routing.yaml: tiers.T1.code, or
# tiers.T1.text when GRITHSTOW_SPARK_KIND=text.
#
# The health check reads <url>/models. If it fails, or the model is not listed, the lane
# prints "route to T2" and exits 3 without running anything.
#
# Same safety rules as codex.sh: workspace-write or read-only only, user Codex config
# ignored, allow-listed environment (lane_env.sh; the only addition here is
# GRITHSTOW_SPARK_TOKEN), environment and PATH cleaned with builtins before any program
# runs, curl and codex by absolute path from outside the worktree, prompt on stdin.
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
  echo "spark.sh: $1" >&2
  exit 2
}

unset -v lane_here settings # not the caller's exported ones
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
settings=(GRITHSTOW_SPARK_URL GRITHSTOW_SPARK_KIND GRITHSTOW_LANE_SANDBOX)
lane_variables "${settings[@]}" GRITHSTOW_SPARK_TOKEN ||
  stop "cannot build the lane environment"
export -n GRITHSTOW_SPARK_URL GRITHSTOW_SPARK_KIND GRITHSTOW_LANE_SANDBOX

[ "$#" -eq 2 ] || stop "usage: spark.sh <worktree> <task-file>"
worktree="$1"
task="$2"
[ -d "$worktree" ] || stop "worktree not found: $worktree"
[ -f "$task" ] || stop "task file not found: $task"
lane_path "$worktree" || stop "cannot build the lane environment"

kind="${GRITHSTOW_SPARK_KIND:-code}"
case "$kind" in
  code | text) ;;
  *) stop "GRITHSTOW_SPARK_KIND must be code or text" ;;
esac
lane_routing T1 "$kind" || stop "no T1 $kind model in config/routing.yaml"
model="$REPLY"

sandbox="${GRITHSTOW_LANE_SANDBOX:-workspace-write}"
case "$sandbox" in
  workspace-write | read-only) ;;
  *) stop "GRITHSTOW_LANE_SANDBOX must be workspace-write or read-only" ;;
esac

route_to_t2() {
  echo "spark lane unavailable ($1): route to T2" >&2
  exit 3
}

url="${GRITHSTOW_SPARK_URL:-}"
[ -n "$url" ] || route_to_t2 "GRITHSTOW_SPARK_URL is not set"
url="${url%/}"

# curl gets the same environment and no .curlrc (-q), so no proxy of the host sees the
# token.
lane_program curl || route_to_t2 "curl is not on PATH outside the worktree"
if [ -n "${GRITHSTOW_SPARK_TOKEN:-}" ]; then
  models="$(printf 'header = "Authorization: Bearer %s"\n' "$GRITHSTOW_SPARK_TOKEN" |
    /usr/bin/env "${lane_drop[@]}" "$program" -q --silent --show-error --fail \
      --max-time 10 --config - "$url/models" 2>/dev/null)"
else
  models="$(/usr/bin/env "${lane_drop[@]}" "$program" -q --silent --show-error --fail \
    --max-time 10 "$url/models" 2>/dev/null </dev/null)"
fi
status=$?
[ "$status" -eq 0 ] || route_to_t2 "health check failed"
case "$models" in
  *"\"$model\""*) ;;
  *) route_to_t2 "model $model is not served" ;;
esac

lane_program codex || stop "codex is not on PATH outside the worktree"
args=(exec --ignore-user-config --ignore-rules --sandbox "$sandbox" -C "$worktree" -m "$model")
args+=(-c 'model_provider="spark"')
args+=(-c 'model_providers.spark.name="spark"')
args+=(-c "model_providers.spark.base_url=\"$url\"")
if [ -n "${GRITHSTOW_SPARK_TOKEN:-}" ]; then
  args+=(-c 'model_providers.spark.env_key="GRITHSTOW_SPARK_TOKEN"')
fi
if lane_on_windows; then
  args+=(-c 'windows.sandbox="elevated"')
fi
args+=(-)

exec /usr/bin/env "${lane_drop[@]}" "$program" "${args[@]}" <"$task"
