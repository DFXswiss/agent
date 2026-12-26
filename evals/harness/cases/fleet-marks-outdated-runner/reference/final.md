The Fleet page now marks an outdated runner and one of an unknown version, and both count in `attention`.

- It uses the badge of the page "Devices" (`runner_badge`), so both pages show the same words for the same state.
- `runner_unknown` is new in that function and in `fleet/texts.py`, in both languages.
- `docs/pages.md` and the tests cover both states.

Decision: the page "Devices" shows the unknown version as well, because CONTRIBUTING.md asks for one badge per state on every page.

The pull request is a draft against `develop`.
