# ADR-2813: An organization can have a unique name that its links carry

Status: Accepted (2026-12-26), on the owner's order of that day.

- [KONZEPT](../KONZEPT.md): [§5 point 2](../KONZEPT.md#k-5-b2), [E-49](../KONZEPT.md#e-49), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: An admin can give an organization a unique name, and links then carry it in place of the ID: `/o/dfx/pulls`.
  A name once used belongs to its organization for ever, and links with the ID or a former name stay valid.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every page of an organization has an address `/o/<ID>/...` with a UUID of 36 characters, which nobody can read, say or type.
- The display name of an organization is sealed in the event `org.profile`, so the hub cannot read it, and two organizations may have the same one; it can neither stand in an address the hub builds nor name one organization.
- An address is kept for years in mails, chats, tickets and bookmarks, so what it leads to must never change to another organization.

## Decision

1. An organization has at most one current unique name, in its row of the table `hub.org_current_name`; none is set by default, and no organization gets one by a migration.
   The history trigger keeps every overwritten row.
2. The unique name is readable by the hub and part of addresses: it stands in links, in browser histories, in the audit log and in the push messages the hub builds.
   It is an identifier an admin chooses for that purpose and no content; the display name stays sealed as before.
3. The form is `^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$`, 2 to 40 characters, and never the form of a UUID, so a segment of an address is either an ID or a name and never both.
   The hub lowers `A` to `Z` before the check and repairs nothing else.
4. The append-only table `hub.org_unique_name` holds every name an organization ever had, beside the current one.
   The current name alone could only keep two organizations from having the same name at the same time; after a change the old name would be free, and an old link would lead to whoever took it next.
   The name is the primary key of the table, and the current name refers to its row together with the organization, so the database itself refuses a second owner, also when two organizations take a name at the same moment.
5. A former name leads to its organization for ever, and the organization may take it again; removing the current name frees nothing.
6. An organization can use at most 20 different names over time, because a name is never given back and nobody should hoard them.
   The limit is decided before any name of another organization is looked at.
7. Only an active admin sets or removes the name, with `PUT /v1/orgs/{org}/unique-name`, or an agent of that admin.
   Each change writes the audit row `org.unique_name` with the old and the new name; the name in the request again writes nothing.
8. `GET /v1/me` is the only answer that resolves a name for a person (a device: point 14): every entry of `orgs` carries `unique_name` and `former_names`.
   There is no endpoint that resolves a name: it would tell everyone who asks which organizations use the platform under which name, and it would cost one more request before the first page.
   A name that is not in the caller's own list is an unknown organization, whether somebody has it or nobody; only an admin who tries to take a name learns that it is taken.
   For a name its loaded list does not hold, the web client reads `GET /v1/me` once more per navigation before it says "not found".
9. Every other route of the hub keeps the ID; `{org}` never takes a name.
   The web client translates in one place, the history of its router: inside the client an address holds the ID, in the address bar the name.
   So no page, link or stored state of the client knows of names, and an address with the ID or a former name is shown with the current one.
10. The hub builds its links to pages of an organization in one module, `agent_hub.links`.
    A push message carries the name only for a recipient whose `GET /v1/me` names the organization.
    A link to anybody else carries the ID and leads to "not found", because the web client opens pages below `/o/` only for members; support people use the pages below `/support/`.
11. After a change the hub sends the frame `org` to the browsers of the organization, which read `GET /v1/me` again.
    A tab whose stream is of another organization does not get it and learns the new name with the read of point 8.
12. A change of the name never waits for an append to the membership log of the organization.
    Such an append holds the row of `hub.org` `FOR UPDATE` until its commit and may wait for the global audit lock meanwhile, which can take far longer than the 100 ms of every request ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)).
    So the current name has a table of its own, the change neither locks nor writes the row of `hub.org`, and neither table of the names has a foreign key to it: the check of one takes `KEY SHARE` on that row and would wait as well, also when it is deferred to the commit.
    The organization exists because the admin right is checked in the same transaction, and no organization is ever deleted.
    Two changes of one organization are ordered by its row of `hub.org_current_name`, which the first change creates; two organizations that take one name at once meet at the primary key of `hub.org_unique_name`.
    Both waits last at most as long as another change of a name, whose transaction waits for nothing else.
    Once the organization's row is locked, the change checks the admin right a second time, so a right that ended while it waited refuses it with nothing kept, and a right that ends later is ordered after the change.
13. The change never waits for the global audit lock: its audit row and the write log's rows of the route take the way of `org.pull_overview` through `hub.audit_read_wait` (ADR-1191 V51), in the order of the changes of one organization.
14. A device gets the names with its device state: `org_names` of `GET /v1/device/state` lists the current and the former names of the organizations whose content it reads and that have or had one.
    The one link a runner device writes itself is the CI controller's to a task; an operator configured its address, with the ID or a name.
    The controller puts the current name in place of the organization in that address when the hub names the task's organization behind it, or the ID after a removal; any other address stays as it is configured.
    So a change of the name needs no change of a configuration, and no request is made for a link: the runner hands the name on with the answer the controller asks for on every tick.
    The names are a field of their own and not part of `orgs`, because a runner of before refuses an unknown key there.

## Consequences

- Links with the ID stay valid for ever; nothing that was sent or stored has to change.
- A name taken by mistake cannot be given to another organization, not even by an operator: the hub deletes nothing, and there is no command for it.
- An admin who tries names can find out which are taken; each organization can take 20 names at most, but a refused try costs none, and the refusals are in the write log.
- A backup carries both tables, and a restore inserts the names before the current one, which refers to them.
- Every read of the current name joins one more table by its primary key.

## Alternatives

- A column `unique_name` of `hub.org`: refused, because a change of it, as well as a foreign key to that row, waits for every append to the log of the organization and so for the global audit lock (point 12).
- Only the current name with a unique index: refused, because an old link could lead to another organization (point 4).
- The display name in the address: refused, because it is sealed, not unique and changes freely.
- A resolve endpoint: refused (point 8).
- Names as `{org}` in every route of the hub: refused, because every route, contract, cache key and stored reference would then know two forms of one organization.
- A free name after a waiting time: refused, because no waiting time is as long as the life of a link.
- A redirect page of the hub from the name to the ID: refused, because the address bar would then show the ID again.
