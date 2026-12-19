# ADR-091: Every subscription at a glance – home card and page "My subscriptions"

Status: Accepted (2026-11-25); §3 corrected 2026-11-26 (what is left, all windows per subscription); §3b added
2026-12-01 (one count of the subscriptions); §3c added 2026-12-02 ("net free" over time); §3d added 2026-12-02
(preview of the next 7 days); §3d changed 2026-12-04 (the chart's preview as long as the range, "now" in the middle);
§3e added 2026-12-04 (the hub computes every figure, the page and the agent tool show the same; §§3b-3d changed
accordingly; "Sorted by"); amended by ADR-703 (2026-12-03): §1, §3b, §3c and §5 - the page also lists and counts
the subscriptions of other owners the user's sessions may use, from the hub's new `shared` of the list, counted by
the hub's summary (§3e); §3d changed 2026-12-07 (the switch is called "Preview"); amended by ADR-754 (2026-12-07):
§5 - one shared with an organization names its owner to the organization's members; amended by ADR-818
(2026-12-08, rule E-73): §3b - the hub decides on the figure of this page, no runner limit and no pool choice; amended by ADR-796
(2026-12-08): §3 - the presentation of the page: `/subscriptions` opens with the hub's figures and the ten least free
subscriptions, the three levels with every (i) are its full list `/subscriptions/all` (with a search over the names;
"Sorted by" is its control "Sort by"), the charts stand behind a disclosure; every figure stays the hub's; amended by
[ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) (2026-12-10): §5 - every member of a workspace sees
the whole use of its subscriptions, and the bar chart "Token use per hour" counts everybody's use per category (ADR-896
§8, 2026-12-12: with the feature `workspace_usage` every session of the active workspace on any access, per person or
per access kind, not only the subscriptions the page lists);
amended by the owner's decision of 2026-12-11 ([ADR-796](796-calm-pages.md) section 8): §3 and §3c - on
`/subscriptions` the two charts stand open directly below the figures (one below the other in the full width, ADR-796 section 8 point 6), up to three
of the subscriptions the figure "Action needed" counts below them, the milestones of §3d folded behind their line and
the switch "Fable" (§3a) in the head of the page, the list of the ten least free closed behind one line (`?list=1`); `?charts=1` is no longer read
Amended 2026-12-14 by the owner's order in [ADR-1189](1189-start-page-net-free.md): while the feature `start_net_free` is on, the figure "Net free (DFX Workspace)" and the course of §3c in the general variant also stand on the start page, from the same reads and components as this page.
Amended 2026-12-19 (§3c, SUB-COURSE, by the Priority 1 owner rule; the owner's confirmation is pending): a hub job computes the course of each range outside the request and stores it; the summary gives the stored course with its time and whether it is current.

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-04](../KONZEPT.md#e-04)
- Deviates from DESIGN.md: no
- Summary: Every subscription at a glance: card on the home page and page "My subscriptions" after the local dashboard (remaining quota: provider rows, windows, every account with all its windows and the binding one, sorted by) from the readings of ADR-090 and, for the operator, the token-file subscriptions;
  records opened in the browser, every figure computed once by the hub and shown alike by the page and the agent tool (§3e; amended by ADR-703: the hub's `shared`, the subscriptions of other owners the user's sessions may use)

Implements [E-30](../KONZEPT.md#e-30) on the readings of [ADR-090](090-every-subscription-logged-in-centrally.md)
(KOR-69, [E-31](../KONZEPT.md#e-31)) and of the operator's token files
([ADR-081](081-model-access-fallback-and-dfx-access-on-own-hardware.md) §6); parity with the agent tool
([E-04](../KONZEPT.md#e-04)) is `agent-platform subscriptions list` of ADR-090 §4.

## Context

The owner of several Claude subscriptions wants their remaining quota on the home page of agent.dfx.swiss, in the
form of the page "Subscriptions" of the local dashboard: one line per provider with the time to the reset, a bar and
the used share; opened, the 5-hour window, the week, the week per model and every account with its own bar and the age
of its measurement; below a table with every column; "detailed" and "sort by used".
Everything is measured centrally
(ADR-090 §4); nothing runs on the user's computer.
The subscriptions that platform devices still read from the
operator's token files are not records and appear only in `GET /v1/orgs/{org}/quotas` (target of
[ADR-538](538-a-runner-is-only-hardware.md), rule [E-62](../KONZEPT.md#e-62): the token files become further
subscriptions of the operator, records measured by the central executor, and end with the strip, P6).

## Decision

1. **No new hub data** (but the samples of §3c and, since 2026-12-04, the figures of §3e; amended by
   [ADR-703](703-subscriptions-my-tasks-may-use.md): `shared` of the list, the subscriptions of other owners the
   user's sessions may use, with their reading and the hub's states - shown as the hub gives them, never opened; the
   user's own use and tasks on them, which the list carries as well, are shown on "Who used how much" only, rule
   E-61).
   The web client reads `GET /v1/me/subscriptions` (records with their newest reading) and opens
   every record itself (`GET /v1/subscriptions/{id}`, checked like every own record) for name, note, address, token or
   none ("not logged in") and use – the hub never sees them.
   A record that does not verify keeps its reading and
   shows "not verifiable (code)" ("nicht prüfbar", §3); one the browser cannot load now (the hub or the own keys do
   not answer, or an unknown author while a log of the user's orgs, or the platform log one of them needs, is
   missing or blocked) is no verdict: it keeps its reading and the hub's need, but the hub's state of it is no
   signed word of the owner and counts as usable nowhere until the record opens.
   The card of the subscription logins in the settings (since [ADR-642](642-every-view-in-one-place.md), 2026-12-04, the section of the page "Manage subscriptions", `/subscriptions/manage`), which loads
   its records itself, says "Noch nicht geprüft" for an unknown author while a log is missing (`unchecked`) and offers
   no step on it.
   For the holder of the platform role `operator` in the verified platform log only,
   the token-file subscriptions are read from `GET /v1/orgs/{org}/quotas` of the organizations the log grants them, once
   per label (the newest read wins; an organization whose answer fails is left out); the hub gives only their fullest
   window, shown as such.
   A token file whose name equals the name of an own record (ignoring case) is that
   subscription, moving from its file to a record (ADR-090 §5): only the record's row is listed, with the file's
   reading when the record has none – nothing is listed twice.
   No display names for token files: they would need a
   new table, and the files are being replaced by records.
2. **Providers are drivers.**
   Rows are grouped by provider; a provider is one entry of a list (display name per ID,
   `claude` and `openai` today) and an unknown ID shows itself, so a further provider needs no change of the view.
3. **Figures: what is left, by one rule.**
   Nothing is computed a second time: every share and figure of the page is
   the hub's (`free_percent` and `account_free` of `agent_hub.subscriptions.summary`, §3e, 2026-12-04; until then the
   page and its card put `freePercent` of `web/src/core/credentials/quotas.ts` together in the browser).
   The browser
   kept `freePercent` only for "Model access and quotas", by the same rule, until 2026-12-10 (owner rule "Das Frontend
   zeigt an, was in der Datenbank steht."): since then that section shows the hub's `free_percent` and `release_at`
   of each token file, and `freePercent` is gone (since
   [ADR-642](642-every-view-in-one-place.md), 2026-12-04, the card and "My own subscription" are gone):
   - **What is left**: E-30 asks for the remaining quota, so
     every figure – shares, bars, the table – is what is LEFT of a window ("82% free"): 100 % less the used share, never
     below 0 %; a window whose reset has passed is free again (as the pool's load of the local dashboard counts it).
     Bars are filled as far as something is left and coloured by it – amber at 30 % left or less, red at 10 % or less.
     The windows are ordered and named as `quotas.ts` reads them (5 hours, week, week per model).
   - **State of a subscription** – usable or exhausted, its binding window, its release – is the hub's, by the one rule
     of ADR-081 §6 (`agent_hub.models.quotas`: `binding_window`, `subscription_state`), extended from the own and the
     operator's subscriptions to every subscription record: `GET /v1/me/subscriptions` names it per record (`state`);
     a token file brings its state and `until` from `GET /v1/orgs/{org}/quotas`.
     The binding window is the window of
     the whole subscription with the highest use (a window whose reset has passed counts 0; the week on a tie; a week
     per model binds only its model); a subscription is exhausted until the latest reset of its full windows (or by
     its latest observed limit); an unreadable one counts as usable.
     Amended 2026-12-15 (ADR-818 §6, "Amendment 2026-12-15"): a full window of the whole subscription without a known reset exhausts it too, for a time nobody knows (no release).
   - **Provider line** (the first level, below).
     The total of all its subscriptions, never its fullest one: "net x%
     free", the mean of the one figure of each subscription (below; 2026-11-27: "wenn ein abo im 5h limit aufgebraucht
     ist, dann musst du es in der gesamtberechnung mit 0% frei kalkulieren"), every subscription weighted equally;
     unreadable ones are left out and named with their number.
     The line says how many subscriptions it stands for
     ("10 subscriptions", with one "1 subscription"), so it is not taken for a subscription of the same name, how many
     the hub counts as usable now ("usable now: 3 of 9") and, when one waits for a known one, the next release ("next
     release 14:05 (in 1 hr 30 min)", the time written as the section "Model access and quotas" writes it, the time
     to it as the time label of the calm pages does since ADR-796: `untilLabel` of `core/calm/time.ts`), counted
     over the hub's states of the listed rows – put together and counted by the hub (`GET
     /v1/me/subscriptions/summary`, §3e; a token file named like a record is that record, which the hub recognises by
     the key of the sealed name the browser sends).
     It is the one count of the subscriptions (§3b).
     There are no
     totals per window.
     The rows only to look at are left out of all of these and named apart ("2 view only").
   - **Every subscription has ONE figure** (2026-11-30, binding: "Wenn die Woche 0% ist, dann muss du das Abo mit 0%
     anzeigen, und wenn das 5h Limit auf 0% ist, dann auch … Die Unterscheidung von 5h limit oder wochenlimit ist egal,
     ich kann es nicht nutzen.
     Was mich interessiert ist: "kann ich es nutzen" und "wann wird es resettet""): one bar
     and one share left – the **product** of the shares left of the windows that count (decision of 2026-11-30: "Das
     Restkontingent von einem Abo ist das Ergebnis aus den Faktoren miteinander multipliziert"; without Fable 5 hours ×
     week, a token file its binding window): 5 hours 50 % × week 50 % = 25 %, 5 hours 100 % × week 30 % = 30 %, and a
     used-up window makes it 0 %; 0 % also while the hub counts it as not usable for another reason (a limit), so never
     a full green bar for a subscription that cannot be used – and, clearly, "usable" or "not usable" with the time: not usable, when it is usable again (the
     hub's release, "usable again 22:00 (in 3 hr 5 min)"); usable, when its tightest window resets ("resets 22:00 (in
     3 hr 5 min)").
     The provider's total "free" is the mean of these products over the usable and the not usable
     subscriptions (2026-11-30: "und die gleiche logik gilt auch auf das total bei mehreren abos" – first the product
     per account, then the mean; never the product of the window totals: one account 5 hours 100 % and week 0 %, another
     5 hours 0 % and week 100 % total 0 %, not 25 %); one only to look at (use "measure only": no own sessions, no pool,
     no organization) is shown but not counted.
   - **Only to look at** (2026-11-30: "sollen auch erfasst und im dashboard mit restkontingent angezeigt werden, aber
     sie sollen nicht genutzt werden können. nur view only"; the hub's category `view` of the summary, §3e: no row in
     `hub.subscription_use`): such a subscription is listed with its one figure, its windows and their resets, marked "view only" in place of "usable" or "not usable" and never red; no
     session uses it (the runner binds only what the sealed use allows, ADR-090 §3).
     It counts in none of the provider's
     totals: not in the net free, not in "usable now: X of N" (neither X nor N), not among the unreadable ones, not in
     the next release; the line names them apart ("2 view only"), and a provider with only such subscriptions shows no
     "usable now".
   - **Not verifiable** (ADR-082 §9.14, 2026-12-02): a subscription whose record does not verify (`unverifiable` with
     its code, e.g. `author_not_writer`) has no name, no use, no hub state and no need in the browser; one that only
     cannot be loaded now (§1) is not this: it keeps its reading and need and is usable nowhere until it opens.
     It is listed
     as "Subscription (not verifiable)" with "not verifiable (code)", why it is never usable and offered to no session,
     and the error catalog's text of the code.
     Like one only to look at, it counts in none of the provider's totals (net
     free, X and N of "usable now", the unreadable ones, the headline, the next release); the line names them apart
     ("1 not verifiable").
   - **Three levels** (2026-11-30, binding: "ganz oben total nutzbar, zum beispiel 10 Abos, netto 30% noch frei / dann
     klick ich drauf und ich sehe die info pro abo / dann klick ich drauf und ich sehe die details mit 5h und 7d
     aufschlüsselung"): (1) per provider one line – "10 subscriptions · net 30% free" with a bar, "usable now: x of y"
     and the next release; (2) a click lists its subscriptions, one line each – name, "usable" or "not usable" (one
     only to look at: the mark "view only") and when, a bar and "net x% free"; (3) a click on one shows its counted windows (5 hours and week; a token file its binding
     one), each with share left, a thinner bar and its reset as time of day and time to it, and the source and age of
     its measurement.
     The clicks replace the switch "detailed", which is removed; there are no totals per window.
     "usable now", "next release" and the orders of "Sorted by" (§3e) follow the same figure (`account_free` of the
     hub, §3e).
     History: before, every
     account showed all its windows side by side, so an account with 5 hours 100 % free, the week 0 % free and the week
     of a model 75 % free looked partly green while it could not be used; then the figure was the smallest window, so
     5 hours 50 % and week 50 % read 50 % instead of 25 %; the provider line first showed totals per window and the
     mean of the binding windows.
   - **Table** (removed 2026-12-02, point 6: it showed the subscriptions a second time; its fields are on the third
     level).
     Per subscription the one figure ("Free": share left and usable or not; "x% · view only" for one only
     to look at) and its time ("Reset"); "Log in now" for a further subscription that is not logged in or not
     readable.
   - "Sorted by" (§3e; until 2026-12-04 the switch "least free first", which also ordered the providers by their
     headline) orders the subscriptions of a list alphabetically, by their figure or by when they are usable again.
     Nothing missing is shown as 0 %.
     A
     measurement older than 60 minutes is marked old; the headline is old when one of the readings it counts is.
     Times
     to the reset read as every calm page writes them (`untilLabel` of `web/src/core/calm/time.ts`, ADR-796): `in 5
     days 19 hr`, `in 3 hr 12 min`, `in 4 min`, `now` once reached (a span under a minute rounds up to `1 min`), and
     `due` for a window whose reset has passed; until ADR-796 they read as the local dashboard's (`5 d 19 h`, `3 h 12
     min`, `4 min`, `<1 min`, due); ages as
     `N s/min/h/d ago`; a release time as the time of day, with the date when it is not today.
   - History (2026-11-26): the headline was first the week of the most-used account and the windows the highest use
     across the accounts – with nine subscriptions it read 99 % while about a fifth of the weekly quota was left.
     Then
     the figures were the used share and each account showed one bar, its week, so an account with 5 hours at 100 % and
     the week at 13 % looked green and free while it could not be used.
     Both did not meet E-30 and were corrected.

3a.
**The switch "Fable"** (2026-11-30: "hier soll es oben einen checkbox geben "Fable" und dann wird die Fable
   restkontingent angezeigt und alles so berechnet als würde man nur fable nutzen wollen. wenn fable nicht aktiviert
   ist, sieht man keine fable restguthaben informationen"; 2026-11-30: "falls oben fable aktiviert ist, werden alle
   angeben ausschliesslich auf dem fable restkontingent berechnet").
   A switch at the top of the page next to "Sorted
   by" (§3e), off by default, kept like it while the page is open.
   The card of the home page has no switch and shows what
   the page shows with it off (the card is gone since [ADR-642](642-every-view-in-one-place.md), 2026-12-04).
   - **Off:** no Fable information anywhere – the week of Fable (`weekly:<model>` whose model names Fable, e.g. "Week
     Fable") is left out of every level.
     Everything is counted on 5 hours × week by the hub's `state`
     (§3).
   - **On:** every figure on all three levels is computed only on what is left for Fable.
     **Corrected 2026-12-02**
     (the owner's report: the total jumped from "net 9.8% free" off to "net 47.3% free" on for the same 15
     subscriptions – a bug): Fable use counts in the 5 hours, the week of all models and the week of Fable, and the
     week of Fable is a cap inside the week (below), so a subscription's Fable figure is **5 hours × the fuller of the
     week and the week of Fable** (`factors`, `window_product` of `agent_hub.subscriptions.summary`, §3e), never
     freer than its general 5 hours × week; a token file's `fable` is the fullest of all three (`agent_hub.models.quotas`).
     The switch reads "Fable only (5h, week and week of Fable)", and every (i) names the windows its view combines.
     The text that follows up to "Does the week of all models block Fable?" records the decision of 2026-11-30 that
     this replaces – it dropped the week of all models from the figure while it was not used up.
     Old text: the factors
     of a subscription are the **5 hours and the week of Fable** – the week of Fable instead of the week of all models
     (decision of 2026-11-30); the 5 hours count because they block Fable too.
     Usable or not and when come from the
     hub's second state `fable_state` of `GET /v1/me/subscriptions`: a subscription is exhausted for Fable while its
     5 hours, its week of all models or its week of Fable is at 100 % or more with a reset in the future – or without a
     known reset (then "not known when usable again", also when another used-up window has a known reset) – or by its
     latest observed limit, released when the last of
     them resets.
     So the week of all models is no factor, but when it is used up it blocks Fable: the figure is 0 %,
     "not usable", and the third level shows that week beside the 5 hours and the week of Fable as the reason – also
     when the 5 hours are used up and fuller and the release is the week's. Level 3 otherwise shows the 5 hours and the
     week of Fable.
     A token file brings `fable` from `GET /v1/orgs/{org}/quotas`: the fullest of its factors – the
     5 hours and the week of Fable, never the week of all models – as its one window (one value, so no product), and
     the release of a used-up one of all three (a used-up week blocks it too); it is exhausted for Fable also while its
     own state is exhausted (a limit binds every model).
     A reading without a week of Fable counts its 5 hours; an older hub without `fable_state` counts the
     subscription nowhere for Fable.
   - **Does the week of all models block Fable?**
     Yes.
     The provider documents that Fable use is part of the overall
     weekly limit and can never exceed it: Fable may use up to 50 % of the weekly limit, use of other models draws from
     the same limit (support.claude.com, "Claude Fable 5.2 launch offers": "you can use up to 50% of your weekly usage
     limits on Fable models"; its example: 80 % of the week used, 50 % of it on Fable – after a reset of the Fable limit
     30 % remain, so Fable use sat inside the week).
     The measurement shows the same structure: the usage document
     (`windows_snapshot`, 05-runner §10.6) reports the week of all models and, beside it, a separate week per model
     (`limits[].kind = weekly_scoped`, "Week Fable") – a cap inside the week, not a quota of its own.
     A live reading of
     a subscription with the week of all models at 100 % and Fable still answering was not available to verify it on
     real data.
     The week of another model never limits Fable (ADR-081 §2).
   - Rule 2026-11-27 holds in both modes: a window used up counts 0 % free.
     3b.
     **One count of the subscriptions** (2026-12-01: "Abos: 1 verfügbar · 1 erschöpft – die information kann nicht
     stimmen").
     The home page showed two lines right below each other, both called subscriptions: the counter of the
     situation view ("Subscriptions: 1 available · 1 used up – next release 21:50", the `summary` of
     `GET /v1/orgs/{org}/quotas`, ADR-081 §6) and the provider line of this card ("Claude 14 subscriptions, usable now:
     12 of 13, …, next release 20:50").
     The summary counted the caller's own subscription and the operator's token files
     of the platform devices only (`hub.operator_quota`: the snapshot lists the token files, never the shared
     subscriptions `sub-<record ID>` the pool uses for new sessions, ADR-090 §3); the provider line counts every
     subscription of the user and the token files once (a file named like a record is that record; amended by
     [ADR-703](703-subscriptions-my-tasks-may-use.md): also every subscription of another owner the user's sessions may
     use, `shared`, with its known limit for a second operator).
     So the two figures
     counted different subscriptions, and their next releases were releases of different subscriptions – both times
     pass as UTC instants from the hub and are written by the same `formatClock` in the user's zone, so the gap of one
     hour was no zone error.
     Decision: the provider line of this card is the **one** count of the subscriptions on the
     platform – one source (every own record and the token files of `GET /v1/orgs/{org}/quotas`; since 2026-12-04 put
     together and counted by the hub, `GET /v1/me/subscriptions/summary`, §3e, the browser bringing only what it alone
     can see: its verdicts and the keys of the sealed names), one rule for usable and exhausted (the hub's states,
     `agent_hub.models.quotas`).
     The summary is removed from the answer, the counter from the situation view; the
     section "Model access and quotas" shows this card in its place; `agent-platform quotas --org` prints no count.
     (Since [ADR-642](642-every-view-in-one-place.md), 2026-12-04, the card is gone: the provider line of the page
     `/subscriptions` is this one count, and the home page and "Model access and quotas" link there.)
     Nothing decided on the summary: the card `quota_choice` ("Your subscription is used up – continue with DFX
     access?") comes from the runner's own limit of the task owner's subscription (`model.fallback`, `wait_until`,
     `dfx_choice`), and the pool chooses among its entries – files and shared subscriptions – itself; only the colour
     of the removed counter (red at 0 usable) followed the summary.
     (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §3 and §6, 2026-12-08, rule E-73:
     this no longer holds.
     The hub decides on the figure of this page - among the organization's subscriptions the one
     with the most "net free" wins (`summary.account_free`) -, keeps the limits itself (`hub.access_limit`) and writes
     the wait and `dfx_choice` of a session with its access order; no runner has a limit of its own, and no pool
     chooses.
     Amended again by ADR-818 §6, 2026-12-16: the hub decides on the product of the share left of the 5-hour window
     and of the week, which equals "net free" for a reading of both windows; a partial reading counts as unmeasured,
     and the owner's own subscription competes as well.)
   - Open (owner's decision): the token files of the platform devices (ADR-052, ADR-079/081 §6) and the shared
     subscriptions of the pool (ADR-090 §3) may name the same Claude account; the hub cannot tell, because a token
     file reports no `account_ref` (HOT-39) – only a name equal to a record's joins them.
     When every token file has
     moved to a record, the files, their snapshot `operator_quota` and the operator part of `GET
     /v1/orgs/{org}/quotas` can be removed.
     3c.
     **"Net free" over time** (2026-12-02: the figure "netto … frei" of every provider as a chart, at the very top of
     the page, above the list).
     The hub keeps no figure of its own but what the figure is computed from: per subscription
     record (primary and further) and per token file of a platform device one sample per 5-minute bucket of its
     measurement time – the reading and the hub's states (`state`, `fable_state`) as `GET /v1/me/subscriptions` gives
     them at that time, a token file's snapshot entry with its windows, from which the hub's answer computes its entry of
     `GET /v1/orgs/{org}/quotas` at that time and after each later reset of its windows (`later`: that entry is computed
     at the time of the request; a sample stored before as that entry is read back with its Fable part as the fuller of
     it and the general value, `fable_floor`: the general value with its reset, a Fable part that is fuller or equal with
     the later of the two resets; a sample stored before 2026-12-02 counted the week of Fable without the week) – written
     with each `quota` item and each `operator_quota` snapshot the hub keeps (an older snapshot changes no sample;
     `agent_hub.subscriptions.history`; the devices measure every 15
     minutes, so every round is a sample; the bucket bounds the rows when a device reports more often) and kept 90 days,
     like the rollups of the monitoring (job `subscriptions.prune_history`; the newest sample of a subscription the page
     lists stays whatever its age, as the page counts its newest reading; since rule [E-66](../KONZEPT.md#e-66) the
     90 days bound what the hub reads, and the older samples are kept in `hub.row_history`, `02-data-model.md` §2.10).
     The hub reads, of each own record, of each record of
     `shared` ([ADR-703](703-subscriptions-my-tasks-may-use.md) §3) and, for the
     organizations the platform log grants them, of each token file the devices list now (the files the page lists), the
     newest sample before a span and the newest sample of each of its steps, and computes every point with the rule of
     the page (§3e, `agent_hub.subscriptions.summary`; until 2026-12-04 the browser did, from `GET
     /v1/me/subscriptions/history`, which is gone): the rows as listed now (provider, name, use –
     "view only" and the provider follow the page) with their newest measurement up to the step's end, whatever its age,
     as the page counts every subscription's newest reading; a record's used-up state whose release has passed by then
     is usable again, as the hub's list computes the state at the time it is read; the switch "Fable" (`for_fable` of `agent_hub.subscriptions.summary`) and
     the totals per category and provider (`sections`) at the step's end – now for the step that holds now, so its point
     is the figure the page shows.
     So the chart follows "Fable" without a second series.
     A step in which no
     subscription of a line (category and provider) was measured – none in the step and none in the 30 minutes (two
     rounds) before its end,
     now for the current step – is a gap, never a line over a time in which nothing was measured; so is a step that
     starts after the hub's now (a span may reach beyond it), which has no measurement yet.
     The
     ranges and steps are those of the monitoring charts (24 h in 5 minutes, 7 days in 30 minutes, 30 days in 2 hours,
     90 days in 6 hours), and before them 1 and 5 hours in 5 minutes (the step of the samples; added 2026-12-02); the
     chart is the monitoring's (uPlot on wide screens with legend and tooltip, a sparkline of
     every line on a phone, the data table).
     It stands above the two categories of the page ("DFX Workspace", "View
     only"; 06-web.md §12.3b) with one line per category and provider – each the total that category shows (`sections`),
     each with its own gaps.
     Parity: `agent-platform subscriptions history --range --fable` (one line per category and
     provider; the hub's course, §3e).
   - A subscription removed since has no line part any more (its samples go with its record); one added later counts
     from its first measurement; "view only" is the use of today, not of the time of the measurement.
   - **The course is computed outside the request and stored** (amendment of 2026-12-19, SUB-COURSE; it needs the
     owner's confirmation, named in the pull request that brings it).
     Reason: the Priority 1 owner rule (CONTRIBUTING.md, "Every hub call within 100 ms", [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)) - every request and every statement within 100 ms, longer work out of the request path with its status shown through the Agent API.
     Computed inside the request, the course of 200 subscriptions over 90 days read 72,000 raw samples with three jsonb values each: the statement took 312 to 361 ms on CI and 275 to 303 ms on a work VM with 4 cores (151 to 161 ms only to send those rows, whatever the plan), 1.6 to 2.6 s with samples every 15 minutes as the devices measure,
     and the computation 0.45 to 0.53 s (violation V11 of `docs/platform/hub-call-inventory.md`).
     Decision: the job `subscriptions.courses` computes the course of a range of the page (1, 5 and 24 hours, 7, 30 and 90 days, each with its lead step) with the rule above (`summary.course_charts`), from the samples of one subscription per statement in short transactions, and stores it per user and range (`hub.subscription_course`);
     `GET /v1/me/subscriptions/summary` with `range` gives the stored course as it is with its time (`as_of`) and whether it is current - the window that holds now and the rows of the answer (their keys, sources, categories, providers, verdicts and the time of each newest reading).
     The route writes nothing for the course, and every commit of the course is a normal, durable one: no durability setting changes.
     The job decides from what the database holds: it keeps every range of each user with a read of the page in the last 15 minutes (the read log's row `read.me.subscriptions.summary`, which the request writes anyway; index `audit_summary_reads`), computing a range whose course is missing or whose window moved, and one whose rows changed once it is 5 minutes old.
     So the first read of a user finds no course, and the job's next pass (every 10 seconds) computes every range; the page reads again after 15 seconds while it has none and says that the course is being computed, and below the chart names the time of the course it shows.
     The keys of the names (§3e) are never stored: for a user shown token files the job stores beside the chart each row's and each token file's figure and measurement per step (`parts`), and a read whose keys fold a token file into a record builds its chart from them by the rule of §3e - the file leaves, the record takes the file's measurement where it has none of its own.
     The job computes in the hub's process and leaves the interpreter to the requests now and then (`agent_hub.subscriptions.jobs.Pace`).
     For the same rows, samples and time the stored course is the course the request computed before, also with the keys of the names (a test compares both for every range).
     What changes: the course is that of the job's time (`as_of`), and the point of the step that holds now is the figure of that time, not of the answer's.
     A course counts as current while its window holds now and no row of the answer got a newer reading since, so without new readings up to the end of that step (5 minutes for 1, 5 and 24 hours, 30 minutes for 7 days, 2 hours for 30 days, 6 hours for 90 days); a reset or release in that time shows in the list's figures at once and in the course from its next computation.
     When a computation fails the answer says so (`failed`), the page names it, and the job tries again after a wait of a minute that doubles with each failure, at most an hour.
     "No figure is stored" above now holds for the samples: the stored course is derived from them and computed again, so a change of the rule applies to every course at its next computation.
     The preview (§3d), the list and every other figure stay computed at the request.
     3d.
     **Preview** (2026-12-02, the next 7 days; since 2026-12-04 as long as the range, "One time axis" below;
     2026-12-02: "dann hätte ich gern eine vorschau auf die nächsten 7 tage in dem ich
     sehen kann wie sich das kontingent wieder auf 100% erhohlt"; the owner approved a mock of exactly this
     presentation).
     The chart of §3c shows how the figure "net x% free" of each of its lines (category and provider)
     recovers if nothing more is used from now on.
   - **In the chart of §3c**, not a second one: left of "now" the course of the chosen range R, a vertical line "now"
     in the middle, right of it the next R (until 2026-12-04: the next 168 hours, whatever the range; "One time axis"
     below) on the same linear time axis on a light background with the caption "Preview · without further use" (its
     short form "Preview" where the area is too narrow, nothing where even that does not fit).
     Each line continues
     there dashed and as steps (the value holds until the next reset, then jumps), with a dot where it first reaches
     100 %.
     A switch "Preview" ("Vorschau"; until 2026-12-07 "Preview as long as the range", "Vorschau gleich lang wie
     der Zeitraum"; until 2026-12-04 "Preview next 7 days") next to the range switch, on by default; off, the chart is
     exactly the chart of §3c.
     While it is on, one sentence behind the (i) beside the title of the chart (above it until 2026-12-11) says that right of "now" is the recovery
     without further use and that every step is the reset of a window or a release; below the chart, per line, when it
     reaches 50 %, 75 % and 100 % free within the next 7 days, whatever the range – the time and the time to it as the
     page writes a release (`formatClock`: the time of day, with the date when it is not today – "from 12/06/2026 13:00
     (in 3 days 18 hr)"), "already now" for a mark it holds now, "not within 7 days" for one it does not reach; a line
     without a figure has none.
     The legend names every line once; the tooltip and the data table (the time "… · preview", now
     "… · now") mark the foreseen values, so the dashes are never the only sign of the preview.
     A phone's sparkline
     draws the same on one time axis (solid up to the line "now", dashed steps on the light background after it, the
     dot at 100 %), labelled with each line's value at now (the figure the list shows, never an older or a foreseen
     one) and the caption of the preview.
   - **The page's own figure, no second rule.**
     Computed by the hub (§3e; until 2026-12-04 in the browser) from the
     rows the page lists (their readings and the hub's states), with the switch "Fable" as the list and the chart
     (`for_fable`): the value of a line at a time `t` is its total of §3 (`sections`: the mean of `account_free` of its
     counted subscriptions) evaluated at `t` (`agent_hub.subscriptions.summary.preview`).
     `free_percent` gives 100 % for a window whose reset has passed, and the
     rule of the week and the week of Fable (`factors`: the fuller one binds) applies at `t` as it does now.
     A
     subscription the hub counts as exhausted is 0 % until its release (`release` of `state`, with "Fable" of
     `fable_state`) and counts with the product of its windows at `t` from then on; one exhausted without a known
     release – or with a release already passed, which the page shows as unknown –, and one without a counted window (no
     product to count with after its release), stays 0 % for the whole preview, so it never drops out of the mean while
     nothing resets (superseded 2026-12-12 by "Every subscription recovers, or is named apart" below).
     A subscription without a figure now (no reading, unreadable, no state) is left out, as on the
     page.
     So the value is constant between the resets of the counted windows and the releases that lie in
     `(now, now + R]` for the chart (`(now, now + 7 days]` for the milestones): those are the steps, never a grid, and
     a moment at which no line changes is no point.
     The preview starts at the hub's time of the answer, the time the
     list is computed at; its value there is the figure the list shows (the page reads the answer again every minute).
     Nothing stored.
   - **Every subscription recovers, or is named apart** (2026-12-12, owner: "Die Berechnung der Vorschau, blaue Linie,
     ist fehlerhaft." – "DFX Workspace" at 4.8 %, 40 of 74 usable: the preview rose for four days and stayed at about
     92 %, never 100 %, while "View only" reached 100 % in two days).
     This replaces the rule above for the time after
     now; the value at now stays the figure the list shows.
     Without further use every window resets within its period,
     so the old rule's "stays 0 % for the whole preview" was the error: a plateau of 92 % means about 8 % of the
     counted subscriptions stayed at 0 % (or a window kept its use) for ever – about 6 of 74.
     Reproduced on fixed
     fixtures of that page
     (`tests/platform/hub/models/test_subscription_preview_recovery.py`: the old rule gives 4.8 % → 26.5 % in 24 hours
     and 92.0 % from day 4 on, the new one 4.8 % → 29.6 % and 100 % at day 4).
     Decision
     (`agent_hub.subscriptions.summary.outlook`):
     - a window without a reset resets at the latest one period after the reading that measured it (5 hours; a week for
       the week, a week per model and a token file's fullest window) – before, it kept its use for ever;
     - a used-up subscription is 0 % until its release; a release that has passed (a token file whose device still
       says used up) is due just after now – before, 0 % for ever; a token file the hub defers (`deferred`, minutes) is
       0 % until the deferral ends – before, 0 % for ever; one without a known release is 0 % until the latest reset of
       its used-up counted windows (the week of Fable without a reset: a week after its reading) – before, 0 % for ever;
     - after its release a subscription without a counted window has no figure, as the list counts it – before, 0 % for
       ever;
     - a subscription that does not recover without an action – refused by the provider (a `blocked` limit of the hub,
       ADR-818 §6, or a token file in the state `blocked`: a new login or reading is needed) or not usable without any
       known end that a reset or a release would bring (a limit without an end, a state that names none) – counts at now
       as on the list and is left out of the line just after now (1 ms, so the point at now stays the list's figure).
       (Amended by [ADR-818](818-the-hub-chooses-the-subscription-of-a-session.md) §6, 2026-12-14: the `blocked` limit of a record ends at a reading or an answered request on it after the block, when it is of the record's current version and the block is not confirmed (ADR-818 §6).)
       The hub names them per line with their reason (`held`: `blocked`, `unknown_release`, with a count); the page
       says it in one sentence below the chart, never folded, and the (i) explains it; the agent tool prints it.
       Each item of `held` also names its subscriptions by their keys, in the order of the list.
       So
       the line reaches 100 % (or the value of the subscriptions that recover) and never ends lower unexplained.
       Not
       chosen: keeping them at 0 % in the line – that is the value the list will show if nobody acts, but it hides
       which subscriptions hold the line down and makes "when 100 % again" never come.
       A refused record of the caller asks its owner for a login in its `need` (`provider_refused`, 03-api.md §4.8),
       unless the measuring device stored a need of its own.
   - **One time axis, "now" in its middle** (2026-12-04: "Der Jetzt-Balken soll immer in der Mitte sein, also die linke
     und die rechte Seite von Jetzt soll immer gleich sein.
     Wenn ich 24 Stunden auswähle, will ich 24 Stunden links, 24
     Stunden rechts."; it replaces the first decision of a linear axis over the range plus 168 hours, which left the
     past of 1 and 5 hours a thin strip).
     With the preview on, the axis is exactly `[now − R, now + R]` for the chosen
     range R (1 h, 5 h, 24 h, 7, 30, 90 days): left of "now" the course of the last R, right of it the preview over the
     next R, computed by the same rule up to `now + R` – not cut at 7 days and not beyond `now + R` (the hub's `ahead`,
     asked for with `ahead=R`; `centred`, `withPreview` keeps only the steps of the left half).
     The course reaches the
     left end: the read window ends with the step that holds now, so the page reads one step more at its start
     (`leadRange`), the step that holds `now − R`, and draws it cut at the left end; without the preview that step is
     left out (`withoutLead`), so the chart is the range as before.
     "Now" is the hub's time of the answer, so it is the
     middle of the axis at every read (every minute).
     The switch is called "Preview" ("Vorschau"; 2026-12-07:
     "'Vorschau gleich lang wie der Zeitraum' ersetzen mit 'Vorschau'").
     The axis ticks are uPlot's for the whole
     span, with the date beyond a day, and each tick gets the room of its widest label, so labels never overlap; the
     line "now" is labelled "now" at its top whenever the area of the preview leaves room for it, and the caption
     shrinks as above.
     The milestones below the chart keep the next 7 days (the hub's `preview`), whatever the range.
     Switching the preview off gives the past the whole width again, "now" at the right end, as before.
     No second
     scale.
   - Parity: `agent-platform subscriptions history --preview [--fable]` adds `preview` – per line its points, its
     milestones over the next 7 days (the milestones of the page) and `held`, the subscriptions that do not recover
     without an action (since 2026-12-12), as the hub gives them (§3e); `subscriptions summary` names the milestones of
     each category and, as `not_recovering` and at the end of its line, those subscriptions per reason.
     Both name each of those subscriptions by its name; from a hub that sends no keys in `held` they name none.
     In `not_recovering` and in `held` one of them also carries the command that logs it in again as `next`, exactly
     when its entry of `subscriptions list` has that command as `next`; the line never holds a command.
     Those names and that command are the tool's own: the page's sentence below the chart gives the count per reason, a
     written exception of `docs/platform/agent-parity.md` (`subscriptions-summary`, `subscriptions-preview`), because the
     page names the subscriptions in lists of their own – on the landing page the list "Waiting for your login or
     check" with three of those that ask their owner for a login or a check in the open, up to ten more behind its own
     closed line and all of them on `/subscriptions/all?waiting=1`, and behind one closed line the ten least free of
     the others, each with its state, and every one in its full list `/subscriptions/all`, its status among its facts on
     a click –, while the tool's summary is one answer of its own, and an agent must know which one to log in without a
     second call.
     `subscriptions summary` also gives the hub's `owner_requests` – the figure "Action needed" and the subscriptions behind it, each named with `next` as above – as `owner_requests` and as its line "Action needed: n (names)", which `subscriptions list` carries as well; from an older hub neither.
     A written exception (`docs/platform/agent-parity.md`): the tool does not
     follow the chart's preview of the range, because it answers with data and has no time axis whose middle "now" would
     be; its 7 days are those of the milestones.
     3e.
     **The hub computes every figure; the page and the agent tool show the same** (2026-12-04, after an agent asked
     "Wie viel Restguthaben haben wir noch bei den Cloud-Abos?" computed its own figure from `subscriptions list` – 24 %,
     then 11.2 % – while the page showed "netto 10.1% frei, jetzt nutzbar: 24 von 38"; the owner: "Ich möchte schon,
     dass du die echten Zahlen benutzt.
     So ein Fehler darf nicht nochmal passieren." and "Ich erwarte nicht von dir,
     dass du das berechnest.
     Ich erwarte von dir, dass du das nachguckst.").
     The figures of §§3-3d were computed twice
     – by the page (`web/src/core/subscriptions/*.ts`) and by the agent tool (`subscriptions history`, its own Python
     twin) – and the tool printed no "net free" at all.
     Decision:
   - **One computation, on the hub**: `GET /v1/me/subscriptions/summary` (03-api.md §4.8, `agent_hub.subscriptions
     .summary`, a port of the page's rule, same right as the page: the caller's own records, the subscriptions of other
     owners the caller's sessions may use ([ADR-703](703-subscriptions-my-tasks-may-use.md): source `shared`, by
     their ID, in "DFX Workspace"), the token files only for the holder of the role `operator`) gives per subscription its one figure (§3), its factors and the windows that
     are no factor, per category and per category and provider the totals – the number of
     subscriptions, "usable now: x of y", "net x% free" with every subscription's part, the next release –, the preview
     of §3d with the times of 50, 75 and 100 % (and, since 2026-12-12, per line `held`: the subscriptions that do not
     recover without an action), and with a span the course of §3c; each with the switch "Fable" off
     and on.
     The page renders it and computes nothing (the client computation is removed); the tool prints
     it: `agent-platform subscriptions summary [--fable] [--sort]` with every figure and one line per category as the
     page shows it, `subscriptions list` the same lines, `subscriptions history` the hub's course and preview.
     The tool's own additions are the names of the subscriptions that do not recover, in that line, in `not_recovering`
     and in `held` of `subscriptions history --preview`, and their login command as `next` in `not_recovering` and in
     that `held` (§3d); every figure stays the page's.
     The
     guide tells agents to use `subscriptions summary` for every "how much is left" question and never to compute it.
   - **What only the owner can see comes with the query** (§1: the hub never sees names or bodies): the IDs of the
     records that do not verify (`skip`: in no figure) and that the client could not load now (`unloaded`: the hub's
     state of them counts nowhere), and per record with a name the first 16 hex digits of the SHA-256 of its name in
     lower case (`names`), by which the hub recognises a token file of the same name (§3b) – sent only by the holder
     of the platform role `operator` with an organization the platform log grants the operator's subscriptions, the
     only one who has token files; nobody else sends a key, so the hub learns no guessable name for nothing.
     The names
     stay sealed: the hub learns a name only by guessing it.
     The category comes from the plaintext mirror of the use
     the hub already keeps (ADR-090 §3).
     *Amended 2026-12-10 (owner rule: "Das Frontend zeigt an, was in der Datenbank steht.
     Punkt.
     Nichts anderes."):*
     `skip` and `unloaded` are gone from the query.
     The hub decides itself from the stored record and keys which
     records verify (`agent_hub.subscriptions.verdict`); what a client could open or load changes no figure, and the
     hub ignores both parameters of older clients.
     `names` stays until the owner decides how a token file is matched
     to a record without the sealed name (pull request 898).
   - **Sorted by** (2026-12-04: "Wir brauchen einen Filter, also sortiert nach und dann kann man auswählen zwischen am
     wenigsten frei, wieder nutzbar … und natürlich noch eine Version alphabetisch"): the switch "least free first"
     becomes one control "Sorted by" – "alphabetical" (the default, the page's former order: the own subscription
     first, then by the name in lower case in code point order – a token file by its label, a record without a name or
     one that does not open by its key –, then by key; the client's, the names are sealed; the page and the tool keep
     the same rule), "least free" (the hub's rank `orders.least_free`: by the figure ascending, none last) and "usable
     again" (`orders.usable_again`: usable now first, then the soonest usable again, an unknown time after them).
     The
     subscriptions of one rank – every used-up one is 0 %, every usable one is "usable now" – are ordered by name, as
     the client computation did before.
     Sorting only, nothing is left out; the tool takes `--sort
     name|least-free|usable-again`.
   - **Old data**: nothing is stored under the old rule – the samples of §3c keep readings and states, no figure – so
     every stored sample is counted by the hub's rule at the next read.
   - The figures are those of the hub's time of the answer; the page reads it again every minute (as before) and when
     the range of the chart changes.

4. **Where.**
   A card on the home page (the situation view of the landing organization, which needs no choice since
   KOR-68 stage 0), the same three levels, with a link to the page `/subscriptions` (the switches, the
   categories of point 6) and from the settings.
   The card and the page load lazily; the first load of the app does not grow.
   Without
   any subscription the card and the page say so and lead to "Add subscription"; a subscription that is not logged in
   offers "Log in now".
   These two are where the login dialogs of ADR-090 hang in; until then they name the agent
   tool's command.
   (Since [ADR-642](642-every-view-in-one-place.md), 2026-12-04: the card on the home page and in the
   settings is gone; the page `/subscriptions`, the overview of the category "AI subscriptions", is the one place, and
   the home page shows the link "Go to your AI subscriptions" instead.)
   While the feature `start_net_free` is on, the home page shows no such link, and the navigation entry "My subscriptions" leads there ([ADR-1189](1189-start-page-net-free.md) §1).
5. **Only the owner.**
   The data are the caller's own records; the token files only for the operator.
   Organizations,
   admins and other members see nothing of it here.
   Amended by [ADR-703](703-subscriptions-my-tasks-may-use.md): the
   caller also sees every subscription of another owner the caller's sessions may use, with its measured use, never
   its owner and nothing of other people's use; the caller's own use and tasks on it are on "Who used how much"
   (rule E-61).
   Amended by [ADR-754](754-the-owner-of-an-organizations-shared-subscription.md): one shared with an
   organization names its owner, as that organization's member list names the member; the pool's names nobody.
   Amended by [ADR-896](896-workspace-members-see-the-use-of-the-workspace.md) (2026-12-10): "nothing of other
   people's use" no longer holds - every member of a workspace sees the whole use of its subscriptions by the sessions
   of the member's organizations, with every person by name ("Who used how much"), and the bar chart "Token use per
   hour" counts it.
6. **One presentation, two categories, (i)** (2026-12-02).
   The page showed every subscription twice – in the levels
   and again in the table.
   The table is removed (rule 06-web.md §12.3b: every piece of information once on a page);
   what only it showed (status, note, use, listed, plan, changed) is on the third level, "Log in now" in the line of
   the subscription.
   The page splits the subscriptions by their use into "DFX Workspace" and "View only", each with
   its own first level, so a subscription only to look at never counts in the total or in "usable now" of the
   workspace.
   Every figure has an (i) that shows how it is computed from the measurements, with its numbers.

## Consequences

- The reported list of the first draft of KOR-68 (values sent from the user's computer) is not built.
- The view refreshes every minute; the devices measure every 15 minutes (05-runner §10.6).
- The browser reads the organizations' logs it has not read yet once before it opens records written by a device
  (their keys come from the verified logs).
