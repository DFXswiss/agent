-- 20261226120245_guest_link_session: The guest's own link to the hub holds session VMs too: vm_kind session with a session VM's ID (ML-06, second part)
-- requires: 20261223194408_guest_link_vm_indexes
--
-- Package ML-06 of docs/platform/runner-host-inventory.md, second part (ADR-2020 D-2020-7 and D-2020-9,
-- contracts/changes/ML-06.md): behind the switch `guest_hub_link` the guest of a session VM links itself to the hub and
-- reports its health with its own key, as the guest of a work VM does since `20261223113814_guest_link`
-- (`agent_hub.guestlink`). A link of a session VM is a row of `hub.guest_link` with `vm_kind` `session` and the session
-- VM's ID (`vm-<8 hex>`, the form of `hub.vm.id`); that the ID's form fits the kind is checked by the hub's model of the
-- request (`agent_hub.guestlink.models.LinkRequest`), so no check mixes the two columns.
--
-- The two checks only widen: every row of the first part satisfies them. They are added NOT VALID like the earlier
-- widenings, so the step reads no row. No index is added: the hub bounds the links of each kind a device makes within
-- ten minutes, so the reads of `guest_link_made` and `guest_link_seen` stay bounded with both kinds.
--
-- The previous hub code runs on this schema unchanged: it writes only `work` rows. After a rollback the session rows
-- stay, and its `states`, which reads every kind, may name them; a runner refuses such an answer as a whole
-- (`guest_states_unread`) and asks each of its work VMs itself, as without the feature, until the session links fall
-- out of the ten minutes `states` reads - no VM is left unasked (contracts/changes/ML-06.md, runbook).

ALTER TABLE hub.guest_link DROP CONSTRAINT guest_link_vm_kind_check;
ALTER TABLE hub.guest_link ADD CONSTRAINT guest_link_vm_kind_check CHECK (vm_kind IN ('work', 'session')) NOT VALID;
ALTER TABLE hub.guest_link DROP CONSTRAINT guest_link_vm_id_check;
ALTER TABLE hub.guest_link ADD CONSTRAINT guest_link_vm_id_check CHECK (vm_id ~ '^w?vm-[0-9a-f]{8}$') NOT VALID;
