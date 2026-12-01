-- A stopped workgroup VM whose restart failed is set aside and replaced (HOT-34, 05-runner.md section 3.3).
-- Number 0047 by the fixed assignment: 0043_git_tree, 0044_dedicated_vm, 0045_vm_replace and 0046_dfx_debug_admission
-- are merged first.
--
-- `vm_broken`: one row per VM whose restart failed (`limactl start` twice, or the guest never became healthy). The VM
-- keeps its row, its Lima instance and its disk for the analysis, but no session is placed on it any more: its
-- sessions move to another VM of the workgroup (pool or clone) and continue from their checkpoints. `code` is the
-- error of the failed restart, `marked_at` when it was set aside. Once the operator deleted the instance after the
-- analysis (`limactl delete`), the reconciliation marks the VM `deleted` and the row no longer counts.
CREATE TABLE runner.vm_broken (
    vm_id text PRIMARY KEY CHECK (vm_id ~ '^vm-[0-9a-f]{8}$'),
    code text NOT NULL,
    marked_at timestamptz NOT NULL
);
