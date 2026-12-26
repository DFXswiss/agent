#!/usr/bin/env bash
# The text of the pull request that enters the heavy test results: open_results.sh <handed-over directory>
set -euo pipefail
source "$(dirname "$0")/lib.sh"

entered="$1"
# plain characters alone, at most 140, in a code span: no markup, no link and no mention
verdict=$(first_line "$entered/verdict.txt" 140)
rows=$(grep -c ',' "$entered/test-results.csv")
printf 'Heavy test results of develop.\n\n'
printf -- '- Verdict of the check: `%s`\n' "$verdict"
printf -- '- Rows entered: %s\n' "$rows"
