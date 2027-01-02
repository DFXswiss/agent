# ADR-5610: A branch is deleted on the order of a person, at the head GitHub itself compares

Status: Accepted (2027-01-02), on the owner's decision of that day about who may delete a branch through the platform.

- [KONZEPT](../KONZEPT.md): [E-102](../KONZEPT.md#e-102), [E-107](../KONZEPT.md#e-107), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: The operation `github.delete_branch` deletes a branch only on the order of a person or of that person's agent with full access, only while the branch stands at the commit the order names, and only with a comparison GitHub itself makes; the platform's ban on deleting binds what the built software does by itself and not such an order.

(Numbered after its pull request, `adr/README.md`.)

## Context

- A person deletes a branch on github.com with one click, for example after its pull request was merged.
- The platform had operations that create a branch, commit to it and push it, and none that deletes one.
  A branch a task no longer needed stayed until a person removed it on github.com.
- Rule [E-66](../KONZEPT.md#e-66) forbids the software to delete of its own accord.
  Whether that ban also holds against a deletion a person orders had to be settled before the operation could be used.

## Decision

### 1. The rule

1. Whatever a person can do directly on github.com is possible for that person through the platform, and so for that person's agent with full access.
   For them the platform is never stricter than GitHub ([E-102](../KONZEPT.md#e-102), [E-107](../KONZEPT.md#e-107)).
2. The platform's ban on deleting binds what the built software does by itself: the hub, the runner, jobs, scripts and agents that act without an order.
   It does not bind what a user or an administrator orders ([E-66](../KONZEPT.md#e-66) point 2).
3. The deletion of a branch is therefore an operation of the platform, `github.delete_branch`.
   It runs only on the order of a person or of that person's agent with full access.
   No job, no background round and no other operation of the platform requests it or deletes a branch as a side effect.
4. The act is attributed in the audit to both: the agent or session that asked and the person it acts for, as for every operation.
5. A session or subagent without full access keeps its limits.
   The operation has the class and the rights of `github.push`, and a session that may not push to a branch may not delete it.
6. Merges into production branches keep their normal way and are no part of this decision.

### 2. What the operation does

1. The order names the repository, the branch and `expected_sha`, the commit the branch must stand at.
   `expected_sha` is required: there is no deletion of a branch "wherever it stands".
2. **A branch is never deleted without a comparison of its head made at GitHub itself.**
   The one request that deletes is a push of the ref alone from `expected_sha` to nothing.
   GitHub compares the old commit with the branch under the lock of the ref, so a branch that got a commit in the meantime stays.
   No other request of the platform deletes a branch, and a push that fails ends the operation.
3. The result names the branch, the commit it stood at and open pull requests of the branch.
   With that commit `github.create_branch` makes the branch again, which is the way back.
4. The pull requests named are those of the repository that were open with the branch as their head, which GitHub closes, or as their base.
   Those another repository has open from the branch, the upstream of a fork, are not read and stay unnamed.
   The platform adds no rule of its own about open pull requests: what becomes of them is GitHub's.

### 3. How it ends

1. A missing branch is `not_found`, and another head is `non_fast_forward` with `head_changed:` and the head found; nothing is deleted.
2. What GitHub refuses - a protected branch, the default branch, a rule of the repository, a missing right - ends `upstream_error`, not retryable, with GitHub's own reason unchanged.
   The platform adds no refusal of its own and rewrites none.
3. An unreachable GitHub, a `429`, a `5xx` and a deletion without an answer while the branch is still there end `upstream_error`, retryable.
4. A push whose answer was lost has deleted the branch when the branch is gone afterwards: that is a success.
5. While that outcome is still open, because the read after the push failed or the branch was still there, the device remembers the operation in its memory.
   A later attempt of the same operation that finds no branch ends as deleted, with the pull requests read before, and never as `not_found`.
   A restart of the daemon in between loses that note; the later attempt then ends `not_found` for the branch that is gone.

### 4. What stays

- The rights of the person: an agent deletes only what its person may delete on GitHub, and GitHub decides that with the token of the person's identity.
- The workgroup's own setting of protected branches holds for the deletion as it holds for a push.
- E-66 for the software itself: nothing the platform builds deletes a branch without such an order, and the hub deletes no received data because of one.
- No feature switch, no new route of the hub and no migration.

## Consequences

- A person who orders the deletion of a branch is not sent to github.com for it.
- The contract change is `GITHUB-DELETE-BRANCH` (`contracts/changes/GITHUB-DELETE-BRANCH.md`); the steps are in [05-runner.md](../spec/05-runner.md) section 12.1 and the type in [03-api.md](../spec/03-api.md) section 9.
