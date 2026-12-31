#!/bin/bash
# agent-resources: cpus=1
# Runs a set of trials of scripts/coordinator_trial.py in a test VM, after scripts/coordinator_trial_setup.sh, in the root
# of the checkout. Every result is a JSON file and a text in trial-out/, and the end names the verdict of each.
#
#   small  the trial's own checks, the profile fast alone (its load figures count), then the comparison without the
#          coordinator and every disturbance at a small size side by side, and at last the full width for 10 minutes to
#          measure the seconds per pull request
#   full   100 tasks with 10 pull requests each, every disturbance together, split over 8 hubs (16 cores)
#   wide   100 tasks with 10 pull requests each on one hub and one database, with the profile fast
set -uo pipefail
. /opt/trial/env
out=trial-out
mkdir -p "$out"

one() {  # one <name> <arguments>: a trial, its verdict in $out/verdicts
  local name=$1
  shift
  python scripts/coordinator_trial.py "$@" --out "$out/$name.json" > "$out/$name.txt" 2>&1
  echo "$name: exit $? $(grep -m1 '^verdict' "$out/$name.txt")" >> "$out/verdicts"
}
export -f one
export out

case "${1:-small}" in
  small)
    files=(scripts/coordinator_trial.py tests/platform/trial)
    set -e
    ruff format --check "${files[@]}"
    ruff check "${files[@]}"
    mypy
    python -m pytest -q -p no:cacheprovider tests/platform/trial/test_trial.py --durations=0 | tail -40
    set +e
    one fast --profile fast --tasks 5 --pulls 10 --minutes 15
    # side by side a hub waits for its neighbours: a time over its limit counts only in a trial that ran alone
    {
      echo "without --profile fast --tasks 5 --pulls 10 --minutes 25 --without"
      echo "all --profile all --tasks 5 --pulls 10 --minutes 25"
      for profile in undisturbed findings twelve_rounds conflicts migrations moving_base red_base runner_failure \
        mutual_order outside person crash crash_before suspended lost_device restarts dies_after_write \
        expired_tokens github_down github_down_long primary_limit secondary_limit webhooks; do
        echo "$profile --profile $profile --tasks 3 --pulls 5 --hours 12 --minutes 8"
      done
    } | xargs -P 7 -I{} bash -c 'one {}'
    one calibration --profile fast --tasks 100 --pulls 10 --minutes 10
    ;;
  full) one full --profile all --tasks 100 --pulls 10 --shards 8 --minutes 70 ;;
  wide) one wide --profile fast --tasks 100 --pulls 10 --minutes 70 ;;
  *) echo "small, full or wide" >&2 && exit 2 ;;
esac

cat "$out/verdicts"
for text in "$out"/*.txt; do
  echo "== $text"
  grep -E '^(verdict|broken limits|  published|  last_change)|^  (never|merged without|waits without|doubled|unknown|failed|route)' \
    "$text" | cut -c1-200 | head -14
done
! grep -q 'exit [1-9]' "$out/verdicts"
