# Inventory: where the platform tells an agent from its person

Rule [E-106](../KONZEPT.md#e-106) and [ADR-4749](../adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md) say that an agent with full access is never restricted compared with its person.
This inventory lists every place that treats the two differently, or could, with a verdict for each.

It has four parts:

- [hub-identity.md](hub-identity.md): the hub's sign-in, accounts, agents, organizations, credentials and vault.
- [hub-work.md](hub-work.md): the hub's tasks, sessions, pull requests, merges and releases.
- [tool.md](tool.md): the commands of the agent tool.
- [web-and-runner.md](web-and-runner.md): the web client and the runner.

## The verdicts

- **unintended**: the agent is refused, limited, delayed or ignored where its person is not, and no written decision covers it.
  It is a defect until it is repaired.
- **deliberate exception**: a written decision names the case.
  Whether it lasts says ADR-4749 alone: its section 4 lists what stays, its section 5 what still lacks the owner's decision.
- **impossible for a program**: the action exists only in a browser or in the person's authenticator, for example the notifications of one browser.
- **not full access**: the place limits only a session or a subagent that was not given full access (rule [E-72](../KONZEPT.md#e-72)).
- **attribution**: the place only records or shows that an agent acted, and the effect is the same.
- **equal**: the place looks at who asks and treats both the same.

A verdict describes the code at the time of the entry.
It permits nothing: a new restriction needs the owner's decision, not a line here.
