# Rules of the units of this repository

This directory holds the requirements that single units of this repository must keep.
They are requirements and no documentation, so the directory lies at the top level and not below `docs/`.
[CONTRIBUTING.md](../CONTRIBUTING.md) keeps the rules that hold for the whole repository.
Every file here is a rules document: it changes only in a rules pull request, which an admin of the repository releases ([Rules documents](../CONTRIBUTING.md#rules-documents)).

## One file per unit

The requirements of one unit stand in `rules/<kind>/<address>.md`, one file per unit.
The path follows the address under which the unit is known from outside, never the place of its code.

| Kind | Address | Example | File of the example |
| --- | --- | --- | --- |
| `endpoints` | route of the Agent API | `GET /v1/stream` | `rules/endpoints/v1/stream.md` |
| `pages` | path of a page of the web app | `/o/:org/settings/merge-rules` | `rules/pages/o/org/settings/merge-rules.md` |
| `operations` | type of an operation | `github.push` | `rules/operations/github.push.md` |
| `jobs` | name of a job of the hub | `audit.checkpoint` | `rules/jobs/audit.checkpoint.md` |
| `commands` | command with its subcommands | `agent-platform repo merge-rule list` | `rules/commands/agent-platform/repo/merge-rule/list.md` |

A unit of another kind gets its kind in this table in the same pull request as its first file.

## From an address to a path

- Each segment of a route or a page path, and each word of a command, is one directory; the last one is the file.
- A parameter stands with its name alone, without braces and colon: `/v1/orgs/{org}/merge-rules` is `rules/endpoints/v1/orgs/org/merge-rules.md`.
- Where a fixed segment has the same name at the same place, the parameter gets a leading underscore, for example `_org`.
- The address `/` is `index.md` of its kind.
- A route has one file for all its HTTP methods; what holds for one method alone stands there under a heading with its name, for example `## GET`.

## The head of a file

A file begins with its address as the title and with the code it applies to:

```markdown
# `/v1/stream`

Applies to: `src/agent_hub/stream/**`
```

`Applies to:` names one or more path patterns from the root of the repository, each in backticks and separated by commas.
In a pattern `*` stands for any characters within one path segment, and `**` for any number of segments.
A changed file that matches a pattern falls under the requirements of that file, and a review checks the change against them.
Below the head stand the requirements, in the present tense and one sentence per line.

## Files

There is no file for a unit yet.
Requirements that stand elsewhere hold there unchanged until a separate order moves them here.
Every new file is listed in this section, with its address and a link.
