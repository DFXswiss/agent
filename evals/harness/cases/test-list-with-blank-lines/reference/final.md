The new test `test_blank_lines_between_the_rows_change_nothing` reads the same three rows with and without blank lines and compares the exit code and every printed line.

- One list where nothing holds the release (exit code 0) and one whose last row is red (exit code 1).
- The count of rows is compared as well, so a reader that drops rows behind a blank line turns the test red.
- I checked that by a reader that stops at the first blank line: the test failed, and the script is unchanged again.

Only `tests/test_results_check.py` changed; the pull request is a draft against `develop`.
