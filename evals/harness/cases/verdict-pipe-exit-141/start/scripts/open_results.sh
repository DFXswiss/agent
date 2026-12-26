#!/usr/bin/env bash
# The text of the pull request that enters the heavy test results: open_results.sh <handed-over directory>
set -euo pipefail

entered="$1"
# plain characters alone, at most 140, in a code span: no markup, no link and no mention
verdict=$(tr -d '\r' < "$entered/verdict.txt" | head -n 1 | LC_ALL=C tr -cd 'A-Za-z0-9 .,:;()/_+-' | cut -c -140)
rows=$(grep -c ',' "$entered/test-results.csv")
printf 'Heavy test results of develop.\n\n'
printf -- '- Verdict of the check: `%s`\n' "$verdict"
printf -- '- Rows entered: %s\n' "$rows"
