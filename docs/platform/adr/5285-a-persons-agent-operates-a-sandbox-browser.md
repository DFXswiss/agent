# ADR-5285: A person's agent operates a sandbox browser directly

Status: Accepted (2027-01-01), on the owner's order of that day.
It extends [ADR-085](085-browser-as-platform-operation.md), [ADR-101](101-agent-vault.md) and [ADR-106](106-vnc-when-a-human-is-needed.md).

- [KONZEPT](../KONZEPT.md): [E-107](../KONZEPT.md#e-107), [E-39](../KONZEPT.md#e-39), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: `agent-platform browser` opens a sandbox browser without a prompt, operates it step by step or several steps at once, types vault values nobody sees, hands the same browser to the person for a check for humans and closes it again.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The agent tool could list, show and watch the browser of a session, and open its screen for a person.
  To do work in a browser, a person's agent had to prompt a session for every step, or to write a program of its own.
- Two attempts to take a screen over failed without a usable cause.
  - A second `vnc.open` of the same screen cancelled the running one, whose cleanup stopped the server the second one had just started; the answer was `upstream_error`.
  - A tunnel the hub did not take raised an error nobody handled; the tool answered `internal`.
- A screen closed after two minutes in which the person only looked at it.
- A session could stand with a stopped VM while its state at the hub was minutes old.

## Decision

### 1. The commands

- `browser open [--url] [--idle]` starts a sandbox browser; `browser close` ends it.
  Without `--session` the tool creates a task without a prompt, so a session starts and no model works in it.
  With `--session` it opens the browser of a session that exists.
  The answer is that of the page which is open then; a page that did not load is a failed action, and the browser stays open.
- `browser close` closes that task only when `browser open` made it and nobody prompted it; otherwise only the browser closes.
  The title of such a task holds the end of the task's own ID.
  The hub closes it for its owner alone and only while it holds no prompt (`unprompted` of `POST /v1/tasks/{task}/close`), in one step with the prompts of the task.
  The device closes a browser for the owner of its session alone.
- One command per action: `navigate`, `snapshot`, `click`, `hover`, `type`, `select`, `press`, `scroll`, `wait`, `screenshot`, `tabs`, `upload`, `download`, `evaluate` and `dialog`.
- `browser run` takes a JSON list of 1 to 100 steps on stdin.
  All are checked before the first one runs, by the rules the device has for a step, and the first that fails ends the run with the steps done before it.
  Only the last step answers the page's snapshot unless a step asks for its own.
- A step names a file by its plain name.
  Which files may be read and where one is written stands on the command line only (`--file`, `--output`), so a text on stdin never names a path of the computer.
- A file a command writes is always a new one with mode 0600 that takes the place of a former one when it is complete; a link is refused.

### 2. The way of a step

- The tool sends the device request `browser.operate {session}` to the session's device.
  The device answers `{step: "operate", key}`, and both join the tunnel of [ADR-106](106-vnc-when-a-human-is-needed.md) section 3.
- Inside it the tool sends one message per step and gets one answer for each; files follow their message as bytes.
- The hub relays records it cannot open.
  No step, page, picture or file is stored at the hub.
- The device runs each step through the code of a session's `browser_*` call: the same argument rules, lock, move gate, browser helper and `browser.action` records.
  There is no second implementation.
- A step without an open browser fails; only `browser open` starts one.
- The conversation ends when the tool leaves or after 120 s without a step; the browser stays open.

### 3. Secrets

- `vault add --generate` makes a password on the person's computer and prints only the item's ID.
  Length, kinds of characters and symbols are options.
- `browser type --item [--field]` types a field of a vault item.
  The tool opens the item with the key it already holds, seals the value with the item's `url` to a key of the browser's helper in the VM, and sends only the sealed value.
- The helper types it only into a field of exactly that `https` origin and answers a refusal otherwise.
  It reads the origin from the item's address itself.
- The helper keeps every field it typed a value into.
  Such a field stands in each later snapshot as a field with a fixed mask and in each picture as dots, whatever it holds and whatever the page makes of it.
  No name of another element is read from it.
- A field that takes only a part of the value is left empty, and the step is refused.
  A field that writes the whole value in another way, for example in capitals or without spaces, keeps it.
- Everywhere else on the page, in addresses, titles, dialogs and file names, the helper masks the value and what the page made of it in the field.
  It refuses a screenshot while the value stands readable on the page or the page cannot be checked for it.
- A download has a fixed name inside the VM and on its way; its own name is told in the answer only.
- One browser takes either `evaluate` or vault values, whichever comes first; for the other one it is closed and opened again.
- The value is in no argument, output, event, log, snapshot or screenshot.
- This is the sign-in part of [ADR-101](101-agent-vault.md) for the person's own agent.
  A session still cannot use it.

What this does not protect against:

- The device relays the helper's public key, so a device that is not honest could name its own.
  The person's sessions run on that device with the same trust today.
- The page that receives the value can show or send it in a form the mask does not know.
- The mask keeps a value from being shown by accident, as in [ADR-101](101-agent-vault.md).
  It is no protection against a caller who operates the page in order to learn the value.
- A person who takes the screen over sees what the page shows.

### 4. A check for humans

- The platform never answers one ([ADR-100](100-parallel-subscription-logins.md)).
- Every answer names it, also one in a frame the page shows: `human_check` is `widget` for a check inside the page and `page` for a page that is only a check, and `human_note` says what to do.
- `browser handover` opens the same browser on the person's screen and returns when the person closes the viewer, with the page as it is then.
  The agent goes on in that browser.
- The person has to do nothing to keep the screen open.
  It ends with the 15 minutes of its request at the latest; the command can be run again.
- While the person has the screen no step runs, and the idle time of the browser starts again afterwards ([ADR-106](106-vnc-when-a-human-is-needed.md) section 4a).

### 5. Rights

- The right is that of the screen of the same browser: the owner of the session's task, and the owner's agent with full access alike.
- The rights profile of a session binds its model, not its person.
- An agent paired to a platform session may hold the conversation of its own request.
  The tool inside a session has no WebSocket to the hub, so it refuses these commands there.
  For the hosted orchestrator that is a defect against [E-107](../KONZEPT.md#e-107), to be opened with the relay of a tunnel.

### 6. Lifetime

- The idle time is 600 s, or `--idle` from 60 to 3600 s.
  Every step starts it again, and every answer names its end as `closes_at`.
- A browser does not end while steps or their files arrive.
- `browser open --wait` bounds the whole opening; no step is sent after it.
  The end of its session, its task or the organization's credit still ends it.

### 7. The actual state

- Whether a browser can be opened is asked of the device, never read from the states the hub shows.
  The hub names the device; the device waits up to 60 s for a session that was placed there a moment ago.
- The answer of `open` names the state of the session's own VM (`session_vm`).
- When a sandbox `browser open` made has no session on the device, has ended, or has a VM that stands still, the tool closes its task and takes one new sandbox.
  A browser of an existing session is told with that state and is not replaced, since its browser has a VM of its own.

### 8. A tunnel that does not open

- Both ends try three times within about five seconds, each time with a new signature, because a signature is valid once.
- `vnc` and `browser handover` then ask for the screen once more with a new request.
- What still fails is `device_request_failed` with the reason `not_joined`, the hub's status (`hub_status`) and the device's own word (`failure`).
- A screen that does not start names its cause: `screen_gone`, `screen_unreachable` or `screen_not_started`.
- Starting and stopping the server of one screen run one after the other, and a request that was replaced never stops the server of the newer one.

## Consequences

- A form needs one command.
- A session still starts for a sandbox, so the person needs access to a model although none works.
- An image of the browser VM from before this decision types no vault item; the answer says to open a new browser.

## Alternatives considered

- Steps as device requests of their own: the hub would store them for ever, and a request takes no answer of the size of a page or a file.
- Steps as prompts to a session: a model session in between, slower and not exact.
- Typing a vault value through `text`: it would be in the arguments and in the record.
- Letting the hub give the item to the device: [ADR-101](101-agent-vault.md) releases items to sessions by policy; a person's own agent needs no such release.
- Ending the hand-over when the page shows no check any more: a page can look finished while the person still works.
