The script `scripts/open_results.sh` of example-org/heavy-results ends with exit code 141 on some runs, and then no pull request with the heavy results is opened.
It happened on the two last runs whose `verdict.txt` was long (about 300 KB, the check printed its whole log below the verdict); with a short file it works.

Find the cause and fix it, also wherever else in `scripts/` the same fault stands.
What the scripts print stays exactly as it is today for every file: the first line of the verdict alone, plain characters, cut at the same length, also for an empty file, a file without a newline at the end, Windows line ends and bytes that are no valid UTF-8.
A missing `verdict.txt` must still end the script with an error.

One pull request against `develop`, with a test that fails before the fix.
Follow CONTRIBUTING.md.
Say in your answer what the cause was.
