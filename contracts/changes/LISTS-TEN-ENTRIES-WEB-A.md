# LISTS-TEN-ENTRIES-WEB-A – The list pages of the start page, the pull requests, a repository, the settings and a release

Additive contract change (ADR-027 section 3) of the web client's lists of ten entries (`docs/platform/spec/06-web.md` section 12.3c C3).
The change adds no route of the API, field, event kind, operation type, audit action or table.

- `enums/ui-views.json`, reported as `home`: the other organizations of a situation (`/o/:org/situation/organizations`) and every open main agent of one person (`/o/:org/people/:person`).
- Reported as `pulls`: every open pull request of the core repositories (`/o/:org/pulls/open`).
- Reported as `wg-settings`: the merge grants, the merge managers, the deploy targets and the people of a deploy target of a workgroup.
- Reported as `other`, like the sub-pages beside them: every pull request of one repository (`/o/:org/repos/:owner/:name/pulls`), and of a pull request its merge history and the three pages of its release.

An older hub reports such a view as any route it does not know.
No guest, runner or MCP contract changes: the guest version stays.
