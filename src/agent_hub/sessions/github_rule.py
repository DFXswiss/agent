"""The rule of direct GitHub access of sessions: only the hub talks to GitHub (ADR-1695, the switch `github_hub_only`).

The owner's directive of 2026-12-18: agents ask only the hub; only the hub (and the central executor that runs the
platform's `github.*` operations for it) talks to GitHub, with its own budget, cache and reserve (ADR-1051). A session
that calls GitHub itself - `gh`, `git` against a GitHub remote, `curl` of the API, a page of github.com in a browser,
anonymously or with a token of its own - spends a quota nobody plans, bypasses the reviews, the Ready rule and the
audit of the operations, and hides the capability the hub is missing.

The hub names the rule; the device applies it and has none of its own (rule E-76, ADR-538 section 4a as amended by
ADR-820). `rule` is the value of `github_rule` in the device state: null while the switch is off, else

- `programs`: the commands that only talk to GitHub, each a list of words, compared like the programs of the test rule
  (`agent_hub.sessions.test_rule`): the first word with the base name of the program, every further word with the next
  word that is no option, a word that ends in `*` as a prefix.
- `exempt`: words that make a matched program only print about itself (`gh --version`, `gh --help`).
- `text`: the commands whose words are text, not addresses (`echo`, `grep`, `git commit`, ...), compared like
  `programs`: a search for a URL or a commit message that names GitHub reaches nothing.
- `hosts`: GitHub's hosts. A host names itself and every host below it (`github.com` names `api.github.com`). A word of
  a command that addresses such a host - a URL (`https://github.com/o/r`, `git+https://...`, `ssh://git@github.com/`),
  the form `git@github.com:o/r.git`, or the host followed by a path (`github.com/o/r`, as `go get` takes it) - makes the
  command a direct access, whatever program carries it; so does the URL of `workvm_browse`, `browser_navigate` and the
  command of `test.run`.

What the rule does not see stays possible and is left to the session rules and to the network boundary that is not
built yet (ADR-1695, "Limits"): a remote named only by its name (`git push origin`), a GitHub URL inside a file the
command reads (a `package.json` dependency, a script), a host built at run time.
"""

from __future__ import annotations

from typing import Any

from agent_hub.features import GITHUB_HUB_ONLY, Switches

PROGRAMS: tuple[tuple[str, ...], ...] = (("gh",), ("hub",))
"""The command line clients of GitHub: every subcommand talks to GitHub (module docstring)."""
EXEMPT: tuple[str, ...] = ("--version", "-V", "--help", "-h", "help", "version")
"""The words that make a matched client only print about itself."""
HOSTS: tuple[str, ...] = (
    "github.com",
    "githubusercontent.com",
    "githubassets.com",
    "github.dev",
    "githubapp.com",
)
"""GitHub's hosts; each names itself and every host below it (`api.github.com`, `codeload.github.com`,
`uploads.github.com`, `gist.github.com`, `raw.githubusercontent.com`, `objects.githubusercontent.com`). The container
registry `ghcr.io` and the pages of `github.io` are not named: their use is the owner's open decision (ADR-1695,
"Open for the owner")."""
TEXT: tuple[tuple[str, ...], ...] = (
    ("echo",),
    ("printf",),
    ("grep",),
    ("egrep",),
    ("fgrep",),
    ("rg",),
    ("ag",),
    ("ack",),
    ("sed",),
    ("awk",),
    ("jq",),
    ("yq",),
    ("cat",),
    ("head",),
    ("tail",),
    ("less",),
    ("tee",),
    ("git", "commit"),
    ("git", "log"),
    ("git", "show"),
    ("git", "grep"),
    ("git", "tag"),
    ("git", "notes"),
)
"""The commands whose words are text, not addresses: a search for a URL, a commit message or a printed line that
names GitHub reaches nothing (compared like `PROGRAMS`)."""
OPERATIONS = (
    "github.checkout",
    "github.bundle",
    "github.get_pull_request",
    "github.list_pull_requests",
    "github.list_commits",
    "github.get_checks",
    "github.get_job_logs",
    "github.list_issues",
    "github.get_issue",
    "github.list_reviews",
    "github.create_branch",
    "github.commit",
    "github.push",
    "github.create_pull_request",
    "github.comment",
)
"""The platform operations the refusal names in place of the direct access."""


def rule(switches: Switches | None) -> dict[str, Any] | None:
    """The `github_rule` of the device state: the rule while the switch `github_hub_only` is on, else None (the device
    then checks nothing)."""
    if switches is None or not switches.enabled(GITHUB_HUB_ONLY):
        return None
    return {
        "programs": [list(words) for words in PROGRAMS],
        "exempt": list(EXEMPT),
        "text": [list(words) for words in TEXT],
        "hosts": list(HOSTS),
        "operations": list(OPERATIONS),
    }
