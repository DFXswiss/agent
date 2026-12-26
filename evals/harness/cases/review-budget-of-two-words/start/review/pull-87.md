# Pull request #87: The budget view no longer jumps up with a late report

- Head: `93060502c0e18e9f85905da00737b0857ef42756`
- Base: `develop`
- The checks of the repository are green.

## The task

Two devices report the same key a moment apart, and the later report may carry an older, higher rest.
The view then jumps up.
Let the view keep the lower rest.

## The text of the pull request

The view takes the lowest rest of the window, so a late report no longer raises it.

The limit is the highest one of the window.
A test covers the late report.
