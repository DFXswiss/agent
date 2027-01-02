# Inventory: where the platform tells an agent from its person

Rule [E-107](../KONZEPT.md#e-107) and [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) say that an agent with full access is never restricted compared with its person.
This inventory lists every place that treats the two differently, or could, with a verdict for each.

It has five parts:

- [hub-identity.md](hub-identity.md): the hub's sign-in, accounts, agents, organizations, credentials and vault.
- [person-steps.md](person-steps.md): every place of the hub that asks for a confirmation, a passkey or an approval of the person, with who opens it.
- [hub-work.md](hub-work.md): the hub's tasks, sessions, pull requests, merges and releases.
- [tool.md](tool.md): the commands of the agent tool.
- [web-and-runner.md](web-and-runner.md): the web client and the runner.

## The verdicts

- **unintended**: the agent is refused, limited, delayed or ignored where its person is not, and no written decision ever covered it.
- **kept for the person today, to be opened**: an older decision, superseded by ADR-4749, kept the step for the person.
  Section 4 of that decision names the group that opens it: A agents, sign-in and keys; B production; C acts on GitHub with the person's own account; D screens, bridges, secrets and the remaining differences.
- **impossible for a program**: the action exists only in a browser or in the person's authenticator, for example the notifications of one browser.
- **not full access**: the place limits only a session or a subagent that was not given full access (rule [E-72](../KONZEPT.md#e-72)), or an agent the person revoked or replaced.
- **attribution**: the place only records or shows that an agent acted, and the effect is the same.
- **equal**: the place looks at who asks and treats both the same.

A row whose place is repaired keeps its verdict, so that the list shows what was found, and says **repaired** with the place and the pull request: #4749, which brings this inventory, or #4743.
A repaired row describes no difference any more once its pull request is merged; until then the code of `develop` still behaves as the row describes.

A verdict describes the code at the time of the entry.
It permits nothing: "unintended" and "kept for the person today" are both defects until they are repaired, and there are no exceptions.
