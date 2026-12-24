# The version of the whole-object PUTs of automation rules and topic types

Additive change of two requests and one answer of work management (ADR-906 sections 2 and 8), so that a save over a
change made since the caller's read is refused instead of overwriting it.
It follows the convention of the workflows and the boards (`PUT /v1/orgs/{org}/workflows/{workflow}`,
`PUT /v1/orgs/{org}/boards/{board}`): the body names `expected_version`, 0 for an object that does not exist yet, and
another stored version is `409 version_conflict` with `detail.expected`, the stored version; nothing is written then.

- `api/org-rule-put.request.json`: optional `expected_version` (0 to 1000000, the highest version the CHECK
  `automation_rule_version` admits), compared with the rule's `version` (`automation_rule.version`, which every
  changing save counts up).
- `api/org-topic-types-put.request.json`: optional `expected_version`, compared with the list's version.
- `api/objects.json` `topic_types`: required `version`, the version of the topic's list (`hub.topic_type_list`,
  migration `20261223132236_topic_type_list_version`), 0 for a topic without a list; the reads and the `PUT` answer it.

Unlike the workflows and the boards, `expected_version` is optional on these two routes: a body without it is saved
without the check, as before.
The web pages of #2182 and #2241 and an agent tool of before this change send none, and a rolling deploy runs the
previous hub code beside the new one; the agent tool of this change sends it on both routes.
A later change may make it required once every client sends it.

A route of its own switches a rule: `POST /v1/orgs/{org}/rules/{rule}/switch` (`api/org-rule-switch.request.json`,
`api/org-rule-switch.response.json`, `INDEX.json`), `{enabled, expected_version}` → `{rule}`, the version required (no
client of before sends it).
It changes the state alone under the version check, counts the version, keeps the saver and checks no person of the
rule again, so a rule naming a person who left the organization can be switched off; its audit row is `rule.switch`
(`audit/rule.switch.json`, `enums/audit-actions.json`).
A save or switch that would change a rule at version 1000000 is `409 conflict` with the new `detail.reason`
`version_exhausted` (`common.json`), before anything is audited or written; one that changes nothing still answers.
The save of before this change counted on unbounded and ran into the table's check there (`503`).
A topic's list of types at its highest version (2147483647, the CHECK of `hub.topic_type_list`) is changed no more the
same way: a `PUT` that would change it, with or without `expected_version`, is `409 conflict` `version_exhausted`
before its first row is written; the stored list again still answers.
The list's trigger keeps the version there instead of counting past it, so a write of the previous hub code is stored
and never fails on the counter.
An older client reads the answer's `version` as an unknown field it ignores; the web client's reads of the topic's
types take only the fields they know.
