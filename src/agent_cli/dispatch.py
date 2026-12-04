"""Take a queued job and prepare its workspace for a detached worker.

Phase 3 of porting the existing runner. Every external effect (store, runner)
is injected; this module only decides the sequence and the payloads. The
original runner fixed the order announcement → output baseline → started →
worker start. The announcement is injected as a callback and is called before
the baseline is captured, so the baseline already holds the bot's own
comment. Taken before the announcement, the baseline would miss that comment,
the later silent-failure check would count it as new output, and every job
would pass.

The worktree holds the code the job is about: the pull-request head, checked
out detached, for a pull-request job, and the default branch for an issue job.
The stored `ref` stays the issue/PR number — the output queries need it — so it
is never a branch name. Whether the number names a pull request is asked from
GitHub first; an unanswered question leaves the job queued rather than
guessing, because checking out the default branch for a pull request would
review the wrong code. Pushing back to a pull-request branch is not part of
this change.

For a pull-request job the row's `head_sha` is overwritten with the commit the
worktree was actually checked out from. Ingest records the head it saw when it
created or re-queued the row, but the pull-request ref may have moved before
this pass fetched it; ingest compares that stored value with the current head
on a later mention, so it must name the commit that was really reviewed. An
unusable resolution is another unanswered question: the job is not started, the
worktree is removed, and the row stays queued rather than run under a head that
may name a different commit.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from . import outputs
from . import workspace
from .runtime import Completed
from .store import Store, utcnow
from . import object_ids


def _strip(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def worktree_path(work_root: str, job_id: str) -> str:
    """Absolute worktree path for the given job under `work_root`."""
    return f"{work_root}/{job_id}"


SESSION_PREFIX = "job-"

# A commit id, and nothing else, is a usable checkout record. A short,
# upper-case or empty answer would name no commit.
_HEAD_SHA = object_ids.FULL_RE


def session_name(job_id: str) -> str:
    """tmux session name for the given job: the whole id, never truncated.

    `reap_orphans` rebuilds the name from the row id and compares it against a
    listing of live sessions, so the mapping must be injective. Replacing
    unsafe characters keeps it so; truncating (as a generic name helper does)
    would make two long ids share a session name and let a live job be reaped.
    """
    return SESSION_PREFIX + re.sub(r"[^A-Za-z0-9_-]", "-", job_id)


def running_slots(store: Store, runner: Callable[[list[str]], Completed], *, socket: str) -> int:
    """Count how many running jobs still have a live tmux session."""
    count = 0
    for row in store.rows("job"):
        if row.get("state") != "running":
            continue
        session = row.get("session")
        if not session:
            # orphan row with no session occupies no slot
            continue
        completed = runner(workspace.has_session_argv(socket, session))
        if completed.returncode == 0:
            count += 1
    return count


def dispatch_queued(
    store: Store,
    runner: Callable[[list[str]], Completed],
    *,
    socket: str,
    repos_root: str,
    work_root: str,
    wrapper: str,
    max_concurrent: int,
    announce: Callable[[dict[str, Any]], bool | None] | None = None,
) -> tuple[list[str], int]:
    """Start as many queued jobs as capacity allows.

    Returns (started_ids, skipped_count). A bad row or a failed runner call
    ends only that one job; the rest of the queue stays processable.

    `announce` posts the "working on this" comment. It runs right after the
    worktree exists and before the output baseline. True means the comment was
    delivered, so the row records that it was announced and a later pass does
    not post a second one. False means it was not posted and cannot be posted
    later; that does not stop the job. None, and an exception, mean the
    activity may still be executed by a later scan: starting the job would let
    that comment land after the baseline, where finalize would count it as the
    job's own output, so the row stays queued.
    """
    if not isinstance(max_concurrent, int) or isinstance(max_concurrent, bool) or max_concurrent < 1:
        raise ValueError("max_concurrent must be a positive int")

    started_ids: list[str] = []
    skipped = 0

    for row in store.rows("job"):
        if row.get("state") != "queued":
            continue

        if running_slots(store, runner, socket=socket) >= max_concurrent:
            break

        repo = row.get("repo")
        ref = row.get("ref")
        job_type = row.get("job_type")
        attempts = row.get("attempts")
        job_id = row.get("id")

        if (
            not isinstance(repo, str)
            or not repo.strip()
            or not isinstance(ref, str)
            or not ref.strip()
            or not isinstance(job_type, str)
            or not job_type.strip()
            or not isinstance(attempts, int)
            or isinstance(attempts, bool)
            or not isinstance(job_id, str)
            or not job_id.strip()
        ):
            skipped += 1
            continue

        bare = workspace.bare_path(repos_root, repo)

        # ensure bare repository exists
        is_bare = runner(workspace.is_bare_argv(bare))
        if not (is_bare.returncode == 0 and is_bare.stdout.strip() == "true"):
            clone = runner(workspace.clone_argv(repo, bare))
            if clone.returncode != 0:
                skipped += 1
                continue

        # refspec + fetch run on every job, whether the bare repo was just
        # cloned or already existed
        refspec = runner(workspace.fetch_refspec_argv(bare))
        if refspec.returncode != 0:
            skipped += 1
            continue
        fetch = runner(workspace.fetch_argv(bare))
        if fetch.returncode != 0:
            skipped += 1
            continue

        worktree = worktree_path(work_root, job_id)

        # `ref` is the issue or pull-request number, never a branch. Ask what
        # it names before choosing a commit: an unanswered probe is not "it is
        # an issue", because checking out the default branch for a pull request
        # would hand the worker unrelated code. The row stays queued either way.
        try:
            probe = runner(workspace.pull_request_probe_argv(repo, ref))
        except ValueError:
            # A malformed `ref` cannot be looked up; the row is skipped like
            # the other unusable rows above.
            skipped += 1
            continue
        answer = (probe.stdout or "").strip()
        if probe.returncode != 0 or answer not in ("true", "false"):
            skipped += 1
            continue

        head_ref: str | None = None
        if answer == "true":
            number = ref[1:] if ref.startswith("#") else ref
            pull = runner(workspace.fetch_pull_argv(bare, ref))
            if pull.returncode != 0:
                skipped += 1
                continue
            head_ref = f"refs/remotes/origin/pull/{number}"
            add = runner(workspace.worktree_add_ref_argv(bare, worktree, head_ref))
        else:
            default = runner(workspace.default_branch_argv(repo))
            branch = (default.stdout or "").strip()
            if default.returncode != 0 or not branch or "\n" in branch:
                skipped += 1
                continue
            add = runner(workspace.worktree_add_argv(bare, worktree, branch))

        if add.returncode != 0:
            updated = _strip(row)
            updated.update(
                {
                    "state": "failed",
                    "outcome": "workspace_failed",
                    "finished": utcnow(),
                    # `supervise` reports this failure, and the target is
                    # already known from the probe.
                    "pull_request": answer == "true",
                    "reported": False,
                }
            )
            store.write("job", "update", job_id, updated)
            skipped += 1
            continue

        # A pull request is checked out from the ref that was fetched a moment
        # ago, not from the head ingest stored: the ref may have moved since
        # that scan. Record what the worktree really points at, because ingest
        # compares the stored value with the current head on a later mention.
        # An unusable answer is like the unanswered probe above: the stored
        # value may name a different commit than the one checked out, so the
        # job is not started. The row keeps that value and stays queued so the
        # next pass tries again.
        if head_ref is not None:
            resolved = runner(workspace.rev_parse_argv(bare, head_ref))
            sha = (resolved.stdout or "").strip()
            if resolved.returncode != 0 or _HEAD_SHA.fullmatch(sha) is None:
                runner(workspace.worktree_remove_argv(bare, worktree))
                runner(workspace.worktree_prune_argv(bare))
                skipped += 1
                continue
            row["head_sha"] = sha

        # The worktree exists now, so the row can record what the probe said
        # and the announcement can be posted against the right target.
        row["pull_request"] = answer == "true"

        # The announcement must come before the output baseline, so the
        # baseline already holds this instance's own comment. A baseline taken
        # first would miss it, and the later silent-failure check would count
        # the comment as new output and pass every job.
        if announce is not None and row.get("announced") is not True:
            try:
                announced = announce(row)
            except Exception:
                # The callback could not report a safe outcome, so the
                # activity may still be posted later.
                announced = None
            if announced is None:
                # The announcement may still be posted by a later scan. A
                # baseline taken now would not hold it, and finalize would
                # count it as the job's own output. Leave the row queued and
                # clean up exactly as the baseline-failure path does.
                runner(workspace.worktree_remove_argv(bare, worktree))
                runner(workspace.worktree_prune_argv(bare))
                skipped += 1
                continue
            if announced:
                # Write at once: a later baseline failure leaves the job
                # queued, and the next pass must not announce it again. A
                # failed write must not strand the worktree, so clean it up
                # exactly as the baseline-failure path does and leave the row
                # queued. The next pass finds the announcement activity
                # already `done`, so it posts no second comment and writes the
                # marker then.
                row["announced"] = True
                try:
                    store.write("job", "update", job_id, _strip(row))
                except (Exception, SystemExit):
                    runner(workspace.worktree_remove_argv(bare, worktree))
                    runner(workspace.worktree_prune_argv(bare))
                    skipped += 1
                    continue

        completed = runner(outputs.baseline_argv(repo, ref))
        baseline_output_ids = None
        if completed.returncode == 0:
            try:
                payload = json.loads(completed.stdout)
            except json.JSONDecodeError:
                pass
            else:
                baseline_output_ids = outputs.parse_baseline_ids(payload)
        if baseline_output_ids is None:
            # An untrusted baseline must not start a worker: a later phase
            # compares against it to decide whether work really happened.
            # The row stays queued so the next pass retries.
            runner(workspace.worktree_remove_argv(bare, worktree))
            runner(workspace.worktree_prune_argv(bare))
            skipped += 1
            continue

        started_ts = utcnow()

        session = session_name(job_id)
        start = runner(workspace.new_session_argv(socket, session, worktree, wrapper))
        if start.returncode != 0:
            runner(workspace.worktree_remove_argv(bare, worktree))
            runner(workspace.worktree_prune_argv(bare))
            updated = _strip(row)
            updated.update(
                {
                    "state": "failed",
                    "outcome": "crashed",
                    "finished": utcnow(),
                    "reported": False,
                }
            )
            store.write("job", "update", job_id, updated)
            skipped += 1
            continue

        updated = _strip(row)
        updated.update(
            {
                "state": "running",
                "session": session,
                "worktree": worktree,
                "baseline_output_ids": baseline_output_ids,
                "started": started_ts,
                "updated_at": utcnow(),
            }
        )
        try:
            store.write("job", "update", job_id, updated)
            started_ids.append(job_id)
        except Exception:
            # The row never reached running, so a leftover worktree would make
            # the next pass find the path already present and fail the job.
            # Kill the session first so the worktree is not pulled out from
            # under a live worker.
            runner(workspace.kill_session_argv(socket, session))
            runner(workspace.worktree_remove_argv(bare, worktree))
            runner(workspace.worktree_prune_argv(bare))
            skipped += 1

    return started_ids, skipped
