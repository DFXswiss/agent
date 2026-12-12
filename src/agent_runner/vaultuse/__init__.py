"""The use of agent vault items without seeing them (ADR-101 decision 2, ADR-904 stage S1b; 05-runner.md section
12.3b): the executing device asks the hub for one item for one session and one tool (`item`), opens it in memory for
that one use and puts the secret in place itself; the session never gets the secret. The first tool is the web request
(`web.request`, `web`, `executors`); the owner's Telegram account (`telegram.find`, `telegram.send`, `telegram`,
`executors`; ADR-904 stage S2b, 05-runner.md section 12.3e) follows the same path."""
