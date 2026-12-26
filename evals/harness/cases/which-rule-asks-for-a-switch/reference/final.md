In force:

- `docs/review.md:5`: a review has to name a merge blocker for a new page without a switch.
- `scripts/check_pull_text.py:13`: the check refuses the text of a pull request that adds a route without the line `Feature flag: <name>`.

Only mentioned:

- `docs/adr/0021-features-behind-a-switch.md:7`: the old decision, superseded by ADR-0048.
- `docs/adr/0048-a-feature-needs-no-switch.md:8`: quotes the old decision to end it.
- `docs/changes.md:3`: tells the history of the rule.
- `CONTRIBUTING.md:5`: a switch only when the order asks for one by name.
- `.github/pull_request_template.md:5`: names a switch only if the order asked for one.
- `docs/switches.md:3`: how switches that exist work.
