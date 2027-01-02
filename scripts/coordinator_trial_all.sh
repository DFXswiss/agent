#!/bin/bash
# agent-resources: cpus=1
# Runs a set of trials of scripts/coordinator_trial.py in a test VM, after scripts/coordinator_trial_setup.sh, in the root
# of the checkout. Every result is a JSON file and a text in trial-out/, and the end names the verdict of each.
#
#   small  the trial's own checks, the profile fast alone (its times are judged), then every disturbance at a small size
#          side by side (their times are shown, not judged). Two more give figures only and no verdict: the comparison
#          without the coordinator, and at last the full width for 8 minutes to measure the seconds per pull request
#   proof  the checks and trials of small that have a verdict, without its two figures. Its end needs no file: the short
#          report of each trial, the verdicts and the judgement, together less than 60 KiB. Name 8 cores for the test VM,
#          it refuses fewer: on those its trials would not all end within one test run. 75 minutes after its first trial
#          began it cuts each one that still runs, which then fails, so that it always ends with its judgement
#   full   100 tasks with 10 pull requests each, every disturbance together, split over 8 hubs that run at once: name 16
#          cores for the test VM, it refuses fewer. Its times are shown, not judged: the hubs share cores and database
#   timed  the first hub of full (13 tasks) alone on the machine, so its times are judged; in a test VM of its own
#   wide   100 tasks with 10 pull requests each on one hub and one database, with the profile fast
#   judge  <verdicts> <name>...: only judges a file of verdicts, as the end of each set does: every name has exactly one
#          line, with exit 0 and the verdict pass, and no other line is there
set -uo pipefail

judge() {  # judge <verdicts> <name>...: 0 when each expected trial and check passed, else a line for each that did not
  local file=$1 name found bad=0 form='^([a-z0-9_]+): exit [0-9]+ (verdict: [a-z]+)?$'
  shift
  if ! [ -f "$file" ] || ! [ -r "$file" ]; then
    echo "not passed: no file of verdicts: $file"
    return 1
  fi
  # the failure is kept before it is said: an output nobody can write must not hide it
  for name in "$@"; do
    found=$(grep -c "^$name: " "$file")
    if [ "$found" != 1 ]; then
      bad=1
      echo "not passed: $name has $found verdicts"
    elif ! grep -qx "$name: exit 0 verdict: pass" "$file"; then
      bad=1
      echo "not passed: $(grep "^$name: " "$file")"
    fi
  done
  while IFS= read -r found || [ -n "$found" ]; do  # the last line may have no end
    if ! [[ $found =~ $form && " $* " == *" ${BASH_REMATCH[1]} "* ]]; then
      bad=1
      echo "not expected: $found"
    fi
  done < "$file"
  return "$bad"
}
if [ "${1:-}" = judge ]; then
  shift
  judge "$@"
  exit
fi

. /opt/trial/env
out=trial-out
# new files, so that no line of an earlier run is judged
if ! { mkdir -p "$out" && rm -f "$out/verdicts" "$out/figures" && : > "$out/verdicts" && : > "$out/figures"; }; then
  echo "error: no new file for the verdicts or the figures in $out" >&2
  exit 2
fi
unwritten=0  # 1 once a line of them could not be written: the set then never passes
latest=      # the second since 1970 at which each trial still running is cut; empty without such an end

run() {  # run <list> <name> <arguments>: a trial, its line in $out/<list>; the last verdict is that of all shards
  local list=$1 name=$2 code
  shift 2
  rm -f "$out/$name.json" "$out/$name.report"
  python scripts/coordinator_trial.py "$@" ${latest:+--until "$latest"} \
    --out "$out/$name.json" --report "$out/$name.report" > "$out/$name.txt" 2>&1
  code=$?
  echo "$name: exit $code $(grep -oE '^verdict: [a-z]+' "$out/$name.txt" | tail -1)" >> "$out/$list" \
    || { unwritten=1 && return 1; }  # below xargs only the exit code says it
}
check() {  # check <name> <command>: one check of the trial's own code, its line in $out/verdicts
  local name=$1 code
  shift
  "$@" > "$out/$name.txt" 2>&1
  code=$?
  tail -30 "$out/$name.txt"
  echo "$name: exit $code verdict: $([ "$code" = 0 ] && echo pass || echo fail)" >> "$out/verdicts" || unwritten=1
  return "$code"
}
judgement() {  # 0 when each expected trial and check of the set passed and every line was written
  local bad=0
  judge "$out/verdicts" "${expected[@]}" || bad=1
  if [ "$unwritten" != 0 ]; then
    bad=1
    echo "not passed: a verdict or a figure could not be written"
  fi
  if [ "$bad" = 0 ]; then
    echo "every expected trial and check passed" || bad=1  # a judgement nobody can read is none
  fi
  return "$bad"
}
export -f run
export out latest

alone=(undisturbed findings conflicts migrations side_by_side moving_base red_base runner_failure mutual_order outside crash
  crash_before hanging_turn suspended lost_device restarts dies_after_write expired_tokens github_down github_down_long
  primary_limit secondary_limit light_start_fails merge_fails webhooks)
set=${1:-small}
case "$set" in
  small | proof)
    [ "$set" = small ] || [ "$(nproc)" -ge 8 ] || { echo "proof needs 8 cores, this machine has $(nproc)" >&2; exit 2; }
    expected=(format lint types unit fast all twelve_rounds person "${alone[@]}")
    files=(scripts/coordinator_trial.py tests/platform/trial)
    check format ruff format --check --diff "${files[@]}"
    check lint ruff check "${files[@]}"
    check types mypy
    # a trial whose own logic is wrong proves nothing: it ends here
    check unit python -m pytest -q -p no:cacheprovider tests/platform/trial/test_trial.py --durations=0 || exit 1
    # the minutes are ends in real time, no limits of a criterion: a trial cut by one fails. All of proof together could
    # take 91 minutes on 8 cores and a test run has 88 with the setup, so they also share one end 75 minutes from now
    [ "$set" = small ] || latest=$(($(date +%s) + 75 * 60))
    run verdicts fast --profile fast --tasks 5 --pulls 10 --minutes 30
    {
      # the longest ones first. Twelve rounds last half a virtual day whatever else there is, so all has 5 pull requests
      # per task, enough for every disturbance; fast and full have 10
      echo "verdicts all --profile all --tasks 5 --pulls 5 --minutes 45 --beside"
      echo "verdicts twelve_rounds --profile twelve_rounds --tasks 1 --pulls 3 --minutes 25 --beside"
      echo "verdicts hanging_turn --profile hanging_turn --tasks 2 --pulls 5 --minutes 25 --beside"
      [ "$set" = proof ] || echo "figures without --profile fast --tasks 5 --pulls 10 --minutes 20 --without --beside"
      echo "verdicts person --profile person --tasks 3 --pulls 5 --minutes 15 --beside"
      for profile in "${alone[@]}"; do
        [ "$profile" = hanging_turn ] || echo "verdicts $profile --profile $profile --tasks 2 --pulls 5 --minutes 12 --beside"
      done
    } | xargs -P "$(($(nproc) * 3 / 4 + 1))" -I{} bash -c 'run {}' || unwritten=1  # 7 at once on 8 cores, 13 on 16
    [ "$set" = proof ] || run figures calibration --profile fast --tasks 100 --pulls 10 --minutes 8
    ;;
  full)
    [ "$(nproc)" -ge 16 ] || { echo "full needs 16 cores, this machine has $(nproc)" >&2; exit 2; }
    expected=(full)
    run verdicts full --profile all --tasks 100 --pulls 10 --shards 8 --minutes 70
    ;;
  timed)
    expected=(timed)
    run verdicts timed --profile all --tasks 13 --pulls 10 --minutes 70
    ;;
  wide)
    expected=(wide)
    run verdicts wide --profile fast --tasks 100 --pulls 10 --minutes 70
    ;;
  *) echo "small, proof, full, timed, wide or judge" >&2; exit 2 ;;
esac

if [ "$set" = proof ]; then
  for name in "${expected[@]:4}"; do  # the first four are the checks, whose output is above
    echo "== $name"
    # a trial that ended without a report says why at the end of its text
    if [ -s "$out/$name.report" ]; then cat "$out/$name.report"; else tail -c 1500 "$out/$name.txt"; fi
  done
  echo "== verdicts"
  cat "$out/verdicts"
  echo "== wall time without the setup: $((SECONDS / 60)) min $((SECONDS % 60)) s on $(nproc) cores"
  echo "== judgement"
  judgement
  exit
fi
echo "== verdicts"
cat "$out/verdicts"
echo "== figures only, no verdict"
cat "$out/figures"
for text in "$out"/*.txt; do
  grep -q '^  scale:' "$text" || continue
  echo "== $text"
  grep -E '^(verdict|broken limits|error)|^  (scale|published|last_fix|longest|never|merged without|waits without|waits for ended|nobody does|doubled|light checks too early|Review 2 too early|wrong job|forbidden re-run|disturbance|write outside|mixed|network|refused|logged|unknown|failed|not observed|decision fails|route over|a pass|statement over)' \
    "$text" | cut -c1-260 | head -24
done
echo "== judgement"
judgement
