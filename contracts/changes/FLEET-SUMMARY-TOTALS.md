# FLEET-SUMMARY-TOTALS – the devices low on capacity and the test VMs together in the fleet's summary

Additive change (ADR-027 section 3), after Review 2 of #3035.
03-api.md section 4.11, 06-web.md section 7.6, ADR-3035.

- `api/platform-fleet.response.json`: the optional `summary.capacity_low`, the devices whose `capacity_low` is true, whatever their state.
  It is no count of `restricted`, which also counts the other restrictions and leaves out a paused or offline device whose capacity is low.
  The hub counts it over the whole platform before any cap, a device beyond the bound of the list from the same row as its state (`agent_hub.platform.fleet.unlisted_states`, `fleet_state.capacity_low_of`).
- `api/platform-fleet.response.json`: the optional `summary.test_vms_total`, the test VMs of the inventory of both kinds together (`test_vms.ci` plus `test_vms.test_run`).
- The fleet page showed both before the one state of ADR-3035 as tiles of their own, the first counted over the listed rows and the second added up in the web; it now shows the hub's figures in the hints of the tiles "Restricted" and "VMs in total", without a tile of their own and without a sum of the web.
- An older hub sends neither, and the web then shows no such line.
- No new statement: both come from rows the hub reads for the summary already.
- Operational data only: counts.
- The stored answer of the fleet (`agent_hub.platform.fleet_store`) takes form 2 with this change and FLEET-STATE-STARTS: a hub serves no answer stored by a release before it, whose reasons may still name `start_failures` (`tests/platform/test_fleet_form.py`).
