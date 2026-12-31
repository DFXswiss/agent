<!--
Title: the first eight characters of the session id, then " - ", then the title.
The rule of this text is CONTRIBUTING.md, section "Pull request text"; the platform refuses a text that breaks it.
A pull request whose changed files all end with .md replaces both sections with the single line "Production impact: none - docs only".
When the platform refuses the labels in bold (summary_labels), write EN: and DE: plain, each alone on its line above its text.
-->

**EN:** <!-- at most four plain English sentences: what changes and why -->

**DE:** <!-- the same in natural German with correct umlauts, at most four sentences -->

## Production impact

<!--
Answer every line after its colon.
"none" needs a reason of at least three words: "none - no process reads the table".
-->

- Running processes: <!-- which processes of the hub, the runner, the guest or the web client, which operations or manual operating steps change -->
- Customers and partners: <!-- what changes for the persons, organizations and repositories of the platform; how many rows in production are affected -->
- Data changes: <!-- migration, backfill -->
- Deploy concerns: <!-- order, configuration, feature switches, companion PRs, rollback -->
- Who has to act after the merge: <!-- person or team and what they do -->

## Depends on / conflicts with

<!--
Answer every line after its colon.
"none" needs a reason of at least three words.
-->

- Companion PRs: <!-- PRs in this or other repositories that must ship together -->
- PRs touching the same files or functions: <!-- links -->
- Merge order: <!-- e.g. merge #123 first -->

<details>
<summary>Details</summary>

- Events: <!-- how an event the change concerns reaches the user, or that the change concerns none -->

<!-- Everything else: the defect, the fix, the tests, the documents. -->

</details>
