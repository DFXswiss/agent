# ADR-2925: Notes about a pull request stay on the platform

Status: Accepted (2026-12-26), on the owner's order of 2026-12-26.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): a session writes and reads notes only on pull requests of repositories assigned to its workgroup (point 1), and the page shows them to the members who reach the repository and to admins, no longer to every member (point 7).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-72](../KONZEPT.md#e-72), [E-76](../KONZEPT.md#e-76), [E-87](../KONZEPT.md#e-87), [E-91](../KONZEPT.md#e-91)
- Deviates from DESIGN.md: no
- Summary: A task writes what it found about a pull request, its own or another task's, with the new operation `pull.note` to the hub instead of a comment on GitHub.
  The task responsible for the pull request gets the note as a notice, members read it on the pull request's page, and sessions read it with `pull.note_list`.
  A plain comment on a pull request of a coordinated core repository is refused.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Tasks posted findings about pull requests as comments on GitHub, also about pull requests of other tasks: a failing test, a slow call, a merge blocker.
- The reviews, reports and closing comments of a pull request are records of the platform already ([pull request records](../pull-request-records.md)); such a finding was the one kind of comment left.
- The responsible task learned of the comment only when its session read the pull request again.
- GitHub needs none of these comments: no check, gate or workflow reads them.

## Decision

1. `pull.note` takes the repository, the number, a class, the text and optionally the head; `pull.note_list` reads the notes of a pull request.
   Any session may use both, a subagent and a reviewing session too, for every pull request the hub keeps.
2. The classes are the three of a finding and `measurement`.
   A note of the class `merge_blocker` holds no merge: only a review record does, which judged the head as a whole.
3. The hub keeps the facts in the clear and never the text, which stays sealed in the operation's parameters.
   The note's ID is the operation's ID, so a reader finds the text by one reference.
4. Notes have a table of their own, `hub.pull_note`, and are no kind of `hub.pull_record`.
   A record never changes, while a note carries its delivery, and a loaded web client refuses an answer with a kind it does not know.
5. The task responsible for the pull request when the note is written gets it as a notice of the kind `note`, once its main session has ended its turn.
   The author's own task is told nothing, and a pull request without a responsible task, or with a closed one, keeps the note on its page alone.
   The notice names pull request, head and class; the session reads the texts itself, because the hub cannot open them.
6. The number of notes has no limit; every read is one page of one index range, and their number is counted up to 1000 only.
7. The page of the pull request shows the newest five and links to a list page of all, both read from one endpoint with the right `org:member`; a member opens the texts of the workgroups they read.
8. A `github.comment` that is a note and nothing else is refused with `note_instead` on a pull request of a listed and coordinated core repository.
   The device names such a comment and the hub decides (E-76).
   A comment on an issue, in a repository the hub does not coordinate, and one that a check or another part of the platform reads is decided as before.
   So is the closing comment the coordinator orders from a session while the hub does not keep the closing as a record.
9. The change has no switch, and comments posted before stay on GitHub.
10. The hosted orchestrator gets both operations as well (`agent_hub.profiles.model.ORCHESTRATOR_NOTES`, duty D7 of [its mission](../orchestrator-mission.md)); without them point 8 would leave it no way to name a merge blocker.
    A migration brings the stored profiles of its tasks and sessions along, because a profile is stored as a snapshot.

## Consequences

- A comment about a coordinated pull request is posted by people only, apart from the comments with rules of their own.
- A session of another workgroup sees that a note exists and its class, not its text.
  The same holds for a session whose rights profile reads only its own task and a note of another task.
- A session finds and refuses only by the pull requests its own organization keeps, because it reads no other organization.
  An orchestrator hosted in a person's private organization therefore gets `not_found` for a pull request of the company, and reaches the responsible task with `task prompt` instead.
- A device before this change posts its comments as before until it is updated.
- A person's own agent outside a task reads the notes through the Agent API and reaches the responsible task with `agent-platform task prompt`; it writes no note, because a note belongs to a session.
  The hosted orchestrator has a session and writes one, so this is the open gap G8 of [ADR-1750](1750-full-parity-of-local-agents-and-the-hosted-orchestrator.md) section 4 (E-91).

## Alternatives considered

- **A new kind of `hub.pull_record`**: see point 4.
- **A finding of a review record**: a finding belongs to a judged head and a run, and it would hold the merge without a review.
- **The whiteboard of the responsible task**: another workgroup cannot write there, and the page of the pull request would not show it.
- **A to-do of the responsible task**: the responsible task decides whether the note is right; a wrong note would keep it open.
