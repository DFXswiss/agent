The lists of example-org/results-check have one blank line between two rows since last week, and no test says that `scripts/results_check.py` judges such a list like one without.
If somebody rewrites the reading, a release could be let through because the rows after the first blank line are never read.

Please add that test, for a list where nothing holds the release and for one where a row does.
Tests only.
One pull request against `develop`, it stays a draft; follow CONTRIBUTING.md.
