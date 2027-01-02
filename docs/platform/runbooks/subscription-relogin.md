# Logging a subscription in again

For the operator when a subscription of "My subscriptions" shows **Check needed** (`check_needed`), **Login needed**
(`login_needed`) or **no data** ("keine Daten") instead of its quota.
The commands are those of the agent tool
(`agent-platform`, guide section 4 "Account"); `subscriptions list` shows `status`, `email`, `use` and, for a
subscription that needs a login, `next` with the command that logs it in.
The primary record gets no login command as `next`; a primary record whose account is already a subscription of one of the user's organizations (`duplicate`) gets the command that removes it.
**Login needed** (`login_needed`) also names a subscription the provider refuses (a `401`/`403` of a session on it): its `need` is `{"cause": "provider_refused", "blocker": "manual"}` with `since` the time of the first refusal that still holds.
A need the measuring device reported wins over it, and it wins over the need of an unreadable reading.
While such a subscription counts in the figure of its category (read, readable and verified by the hub), `subscriptions summary` names it among those "refused by the provider (a new login: …)".
A further subscription's refusal may also end by itself, without a login, when a reading or an answered request shows its current version works after the block, unless the block is confirmed (ADR-818 §6); a refusal that still holds after the next reading needs the login.
The commands and the options are the same for the subscriptions of both providers; only section 2 differs, because the pages of the providers do (section 2a for ChatGPT).
Placeholders: `<subscription_id>`,
`<request_id>`, `<address>` (the address the subscription signs in with).

**Central procedure (rule [E-62](../KONZEPT.md#e-62), [ADR-538](../adr/538-a-runner-is-only-hardware.md)).**
The login,
the mailbox sign-in and the check belong to the central executor of the platform, never to a runner device.
Until the
central executor takes `claude.login` and the checks (ADR-538 P2), the "device" and "platform device" of this runbook
are the runner devices of the platform: that is the **legacy path**, which ends with the strip
([runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device)).
Once a central executor is
named ([central-executor.md §4](central-executor.md#4-name-it-the-central-certificate)), the hub prefers it for these
requests, and it measures and renews the subscriptions.
The commands of the agent tool stay the same; only the place
that answers them moves.

## 0. In the web: an organization's subscription, by an admin (the way for everyone)

An active admin of the organization does this on "Organization subscriptions that need action" (`/subscriptions/orgs`; the red link "Subscriptions of your organizations need action" of "My subscriptions" leads there), one row at a time; each row names its organization.
While the device's browser gets through, it needs no mailbox access and no password of the person.

1. **Own mailbox first.**
   A row that says "no mailbox stored for an automatic login" (`mailbox_missing`) needs the subscription's own mailbox:
   **Own mailbox**, then the IMAP server, port (993), user name, password and the address of that mailbox, then
   **Check**.
   Only someone who holds that mailbox's password can enter it, once; the record keeps it under the organization's key
   and no admin needs it afterwards.
   Without an own mailbox the login runs as the plain relay of section 2, and someone must read that mailbox by hand.
2. **Log in now.**
   The device opens the provider's page in its own browser.
   When the provider shows a check for humans, its picture appears in the row: click the box **once**.
   The device then sends the address itself, reads the sign-in mail from the own mailbox and finishes; the row shows
   the progress and then "logged in".
3. **When the provider still refuses the device's browser** (the same check after the click, or no picture within a
   minute): **Sign in myself in my own browser**.
   For a ChatGPT subscription the row shows the address and a one-time code; continue as in section 2a.
   For a Claude subscription the row shows the authorization link; continue as in steps 1-7 of section 2 (sign out of claude.ai first, the
   address of the subscription, the sign-in mail from the subscription's own mailbox, Authorize, the code into the
   row).
   This needs someone who can read that mailbox: the device does not hand its sign-in mail to a person (the owner's
   decision of 2026-12-23, E-62; that moves with the login to the central executor, ADR-538).
4. **Verify.**
   The row leaves the box with the device's next measurement (normally within a minute); the tile
   `GET /v1/health/subscriptions` counts it as measured.

A login started with the agent tool cannot be answered in the web: its pictures and answers are sealed to the tool's
own key.
"Log in now" in the web starts a new login of the same subscription instead; it replaces the tool's one only when
the same person started both on the same device (a login of another admin runs beside it).

Needs (2026-12-22): the hub and the web of the pull request "Fix the human-check loop of the automatic subscription
login", and on the device that holds the organization's key a runner of that release with a work image built from it
(the root maintenance builds it after the update, `workvm image list` shows it `current`), with the mailbox automation
on (`LOGIN_AUTOMATION`, the default of a platform device); a device with it off starts the plain relay of section 2.

## 1. Automatic login from the agent tool

```sh
agent-platform subscriptions login --id <subscription_id> --automatic
```

The device signs in through the mailbox and needs no browser.
Use it only when the subscription has **its own mailbox**: `subscriptions list` shows its address under `mailbox`, and
`subscriptions mailbox --id <subscription_id> --check` lets a platform device sign in to it.
A check for humans on the way is answered with `subscriptions check --request <request_id> --click X,Y` by a person
(an agent's click is refused); one click on the box is enough.
Otherwise take section 0 or the manual path (section 2).

For a ChatGPT subscription the account must allow a login with a one-time code (section 2a, step 1); else the login ends its automatic part with the `reason` `device_code_off`.

## 2. Manual login of a Claude subscription

One subscription at a time: finish steps 1–8 for it before you start the next.
A second login in the same browser
signs in with the account of the first.

1. **Sign out of claude.ai first.**
   In the operator's browser, log out of claude.ai, then open claude.ai in a new tab:
   it must redirect to `/login`.
   If it does not, you are still signed in, and the authorization request of step 2 is
   approved silently for the account that is signed in, not for the subscription.
2. **Start the login.**

   ```sh
   agent-platform subscriptions login --id <subscription_id>
   ```

   The tool prints the authorization link ("authorize the Claude login at: …") and opens it by itself in the
   program of `AGENT_PLATFORM_BROWSER`, else in the system's default browser.
   If that is not the browser of step 1,
   close the tab it opened and open the link in the browser of step 1; or set `AGENT_PLATFORM_BROWSER` to that browser
   before the command.
   Note `<request_id>` and the `state` and `code_challenge` of the link.
3. **Set the address yourself.**
   Clear the address field and type `<address>`, then read it back.
   The field may be
   filled from the record (login hint), and that value can be stale.
4. **Continue with email.**
   The person clicks "Continue with email".
5. **Magic link.**
   Take the newest mail of claude.ai from the subscription's mailbox (look in spam too) and open its
   link in the **same** browser.
   If a code is shown, enter it in the tab that waits for it.
6. **Check before "Authorize".**
   The page says "Signed in as `<address>`", and the `state` and `code_challenge` in its
   address bar equal those of the link of step 2: the page belongs to this request, not to an older one.
   If anything
   differs, do not authorize: close the tab, sign out (step 1) and start again at step 2.
7. **Send the code.**
   Authorize, copy the shown code and send it on stdin:

   ```sh
   printf '%s' "$CODE" | agent-platform subscriptions login --request <request_id> --code
   ```

8. **Verify.**
   `agent-platform subscriptions list` must show the subscription with `email` `<address>` at once.
   Its
   `status` turns `logged_in` with the device's next measurement, normally within a minute (later while the wait after
   a `429` of the usage endpoint runs, or while a failing reading is tried again - at most about 8 minutes, then with
   the next 900 s round; 05-runner.md §10.6a); until then it may still show the old
   `check_needed` or `login_needed`.
   The refusal of the provider (`provider_refused`) ends at once with the login, which stores the record again.
   If the address is wrong, log it out at once
   (`subscriptions logout --id <subscription_id>`) and start again at step 1.
   Then sign out of claude.ai before the
   next subscription.

## 2a. Manual login of a ChatGPT subscription

The page works the other way round: the tool shows an address and a one-time code, the person enters the code there, and nothing comes back.

1. **Allow the login with a code, once per account.**
   The account's holder switches it on in the security settings of ChatGPT; for the account of a workspace its administrator allows it in the workspace's permissions.
   Nobody else can do this step, the platform included.
2. **Sign out of ChatGPT first**, or use a private window, so that the page does not take another account that is signed in.
3. **Start the login.**

   ```sh
   agent-platform subscriptions login --id <subscription_id>
   ```

   Note `<request_id>`, the address and the code.
4. **Confirm.**
   Open the address, sign in with `<address>`, enter the code and approve.
   Enter only a code you started yourself.
5. **Follow it to the end.**

   ```sh
   agent-platform subscriptions login --request <request_id> --wait 120
   ```

6. **Verify** as in step 8 of section 2.

## 3. Read-only subscriptions (measure only)

A subscription that is only measured serves no session besides measuring: in `subscriptions list` its `use` is
`{"pool": false, "orgs": []}` (the default of a new subscription).
A login again keeps name, note and use, so it
switches nothing on.
Check `use` after step 8 of section 2; if an organization or the pool appears, set it back:

```sh
agent-platform subscriptions use --id <subscription_id> --measure
```

Do not run `subscriptions use` with `--org` or `--pool` for such a subscription.

## 4. Why a login had to be renewed by hand

The log of the device that measures the owner says why the provider refused to renew a login; the provider's own text is never logged.
A login of the first agent program (section 2) writes `renew_refused id=<subscription_id> status=400 cause=<word> unanswered=<yes|no>`.
One of the second program (section 2a) writes the same words as `program_renew_refused owner=<owner_id> id=<subscription_id> …`, without `id` for a primary record.
`renew_failed` and `program_renew_failed` with a `cause` are refusals the device tries again, since the provider did not call the login dead.

1. Find the line of the time at which the subscription began to need a login (`since` in `subscriptions list`).
2. Read `cause` and `unanswered` together:
   - `cause=expired` with `unanswered=no`: the provider calls the login expired; whether that is a greatest age of every login is not verified, step 4 helps to tell.
   - `cause=revoked`: the provider or the account's holder ended the login, for example with "sign out everywhere".
   - `cause=replaced`: another request used the same refresh token before.
     With `unanswered=yes` it was most likely this device's own request whose answer was lost; look for the `renew_failed … error=ReadTimeout` before it.
   - `cause=not_found`: the provider no longer knows the login, which says neither how nor when it ended.
   - `cause=unknown`: the answer named no reason, or several; only `unanswered` and the age of the login help.
3. `unanswered=no` is no proof: the note is kept in memory, so look for a restart of the runner and for another device that measured the owner since the last `renewed` line.
   A line `renewal_failed_at_stop` names a renewal the stop of the daemon cut off.
4. Compare the time of the line with `login_ends_at` of `subscriptions list`, which stays visible after the refusal until the next login or a logout.
   A refusal at about that time fits an end the login had from the start, one long before it has another reason.
   Without the field nobody told an end, and this step says nothing.

Several logins of about the same age that are refused with `cause=expired` within a few days suggest a greatest age, which no provider's answer has confirmed: logging in the remaining ones of that age early does no harm and may avoid a gap.

**Login needed** with the cause `login_ending` is the early word of it: the login still works, and a new one before `login_ends_at` leaves no gap.

## 5. Pitfalls

- **Stale login hint:** the address field can be prefilled from an old record; always type and check the address
  (step 3).
- **Silent approval with another account:** while the browser is still signed in to claude.ai, the request is approved
  for that account without a question; the subscription then holds the wrong account (steps 1 and 6).
- **Magic-link fragment lost:** some automation (a link opener, a preview, a script that passes the link on) drops the
  part after `#`; the link then fails.
  Copy the whole link into the address bar of the browser.
- **Requests expire:** an authorization request is valid for a few minutes only.
  If the code is refused, start again
  at step 2 with a new request instead of reusing the old link or code.
