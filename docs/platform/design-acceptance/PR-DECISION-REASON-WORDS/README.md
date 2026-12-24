# Design acceptance of PR-DECISION-REASON-WORDS: the shared words of the stored decision

The pictures of the card "Records of the platform" on the page of a pull request, before and after its reasons are said in the words of auto-merge (the specification is [06-web.md](../../spec/06-web.md), "The records of the platform").
The list itself is the one of [PR-DECISION-REASONS](../PR-DECISION-REASONS/README.md).
A record of its time: the pictures are not kept up to date afterwards.

**How they were made.**
With Playwright (Chromium) in a work VM: the component `PullRecords` with the client's own stylesheet, built once from `develop` at `49bb0ad5` ("before") and once from the pull request ("after").
Both got the same answer of the test double of the hub: a decision that waits, with the blockers `draft_hold`, `not_mergeable`, `changes_requested`, `pr_text`, `protected_path`, `merge_method` and `checks`.
Desktop: 1280 CSS px wide.
Phone: 390 CSS px wide.

**File names.**
`01-reason-words-<before|after>-<light|dark>-<desktop|phone>.png`.

| | Before | After |
|---|---|---|
| Phone, light | ![Before, light, phone](01-reason-words-before-light-phone.png) | ![After, light, phone](01-reason-words-after-light-phone.png) |
| Phone, dark | ![Before, dark, phone](01-reason-words-before-dark-phone.png) | ![After, dark, phone](01-reason-words-after-dark-phone.png) |
| Desktop, light | ![Before, light, desktop](01-reason-words-before-light-desktop.png) | ![After, light, desktop](01-reason-words-after-light-desktop.png) |
| Desktop, dark | ![Before, dark, desktop](01-reason-words-before-dark-desktop.png) | ![After, dark, desktop](01-reason-words-after-dark-desktop.png) |
