The cause was the pipe into `head -n 1`: `head` ends after the first line, the command before it then writes into a closed pipe and dies with SIGPIPE, and `pipefail` turns that into exit code 141.
A short file fits into the pipe before `head` ends, so only long files failed.

- `first_line` in `scripts/lib.sh` now cuts the line in the shell, without a pipe.
- `scripts/open_results.sh` and `scripts/notify_results.sh`, which held the same fault, both use it.
- The printed text is the same for every form of the file, and a missing file still ends the script with an error.
- The new test runs both scripts with a file of 20 000 lines and was red before the fix.

The pull request is a draft against `develop`.
