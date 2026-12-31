"""Configured PR readiness, based on live CI rather than a cached green rollup.

This reconciler never runs tests, submits reviews, or merges pull requests.
The caller must serialize guard invocations within the group of a pull request (`pr`) and within the `sweep` group, not across both groups.
"""
from __future__ import annotations

import json
import posixpath
import re
from collections import Counter
from typing import Any, Mapping, Sequence

from .a38_review import (
    BLOCKING_REVIEW_REASON,
    LIFECYCLE_REASON,
    SECOND_REVIEW_MISSING,
    _utc,
    is_stale_review_reason,
    is_wrong_head_reason,
    stale_review_heads,
    wrong_review_heads,
)
from .readme_only import pull_is_guard_docs_only
from .workflow_approval import (
    _counts_for_ready_inventory,
    _field,
    _merge_listed_runs,
    _retry_pause,
    _runs,
    _timestamp,
)

AUTH_MARKER = "<!-- PR-GUARD:CI-AUTH:v1 -->"
STATE_MARKER = "<!-- PR-GUARD:LIFECYCLE:v1 -->"
CANCEL_MARKER = "<!-- PR-GUARD:CI-CANCEL:v1 -->"
MANUAL_MARKER = "<!-- PR-GUARD:CI-MANUAL:v1 -->"
RESULT_MARKER = "<!-- PR-GUARD:CI-RESULT:v1 -->"
MERGEABLE_ATTEMPTS = 3
MERGEABLE_RETRY_DELAY_S = 2.0

_FINISHED_CONCLUSIONS = frozenset({
    "success", "failure", "cancelled", "skipped", "timed_out",
    "neutral", "startup_failure", "stale",
})

_GITHUB_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
_MANUAL_EVENTS = frozenset({"pull_request", "workflow_dispatch", "repository_dispatch"})
_DRAFT_HELD_PREFIX = "draft held by "
_DRAFT_HOLD_UNAVAILABLE = "draft hold unavailable"
_DRAFT_HOLD_PENDING = "draft hold pending"


def _await_mergeable(
    api: Any, path: str, pull: Mapping[str, Any]
) -> Mapping[str, Any]:
    for attempt in range(MERGEABLE_ATTEMPTS):
        if pull.get("state") != "open" or pull.get("mergeable") is not None:
            break
        _retry_pause(api, MERGEABLE_RETRY_DELAY_S * (attempt + 1))
        pull = api.get_json(path)
    return pull


def a38_passed_job_names_from_comment(body: str, head: str) -> frozenset[str]:
    """Names and ids of passing jobs in an exact-head A38 report comment."""
    from .local_ci import LocalCiError, parse_comment

    try:
        report = parse_comment(body)
    except LocalCiError:
        return frozenset()
    if report.head != head:
        return frozenset()
    names: set[str] = set()
    for run in report.runs:
        if run.result == "pass":
            names.add(run.name)
            names.add(run.id)
    return frozenset(names)


def a38_passed_job_names(api: Any, assessment: Any, pull: Mapping | None) -> frozenset[str]:
    """Names and ids of jobs that passed in the verified author A38 report.

    Used so a skipped or neutral GitHub required check does not block Ready
    when the matching local-CI job already passed. Cancelled and failed
    GitHub required checks still block.
    """
    if not assessment.ok or assessment.status != "pass" or assessment.report_status != "pass":
        return frozenset()
    from .a38_guard import collect_comments, fetch_pull, reload_gate_report
    snap = fetch_pull(api, assessment.repo, assessment.pr)
    comment = reload_gate_report(
        api, snap, collect_comments(api, assessment.repo, assessment.pr)
    )
    if comment is None:
        return frozenset()
    return a38_passed_job_names_from_comment(
        str(comment.get("body") or ""), assessment.head_sha
    )


def a38_covers_required_check(passed_names: frozenset[str], required: str) -> bool:
    """True when a passing A38 job name or id matches the required GitHub check."""
    if not required:
        return False
    for name in passed_names:
        if name == required or required_check_matches(name, required):
            return True
    return False


def a38_accepts_skipped_or_neutral(
    required: object,
    conclusion: object,
    *,
    passed_names: frozenset[str],
) -> bool:
    """True only when an A38 pass covers this skipped or neutral check."""
    return (
        isinstance(required, str)
        and conclusion in {"skipped", "neutral"}
        and a38_covers_required_check(passed_names, required)
    )


def required_check_matches(check_name: object, required: str) -> bool:
    """Return whether a GitHub check run satisfies a required_checks entry.

    Reusable-workflow jobs publish ``{caller name} / {called name}``. A required
    name ``Full-stack E2E`` must match that expanded form, not only the exact
    caller name. Other prefixes (``Testing`` vs ``Test``) must not match.
    """
    if not isinstance(check_name, str) or not required:
        return False
    return check_name == required or check_name.startswith(required + " / ")


def is_unexpanded_github_expression(name: object) -> bool:
    """True when a GitHub check name still contains an unevaluated expression.

    A matrix job whose ``if:`` never ran is recorded as
    ``Analyze (${{ matrix.language }})`` instead of ``Analyze (javascript-typescript)``.
    That placeholder is not a test result.
    """
    return isinstance(name, str) and "${{" in name


def check_name_is_required(name: object, config: Mapping) -> bool:
    """True when ``name`` matches any lifecycle ``required_checks`` entry."""
    if not isinstance(name, str):
        return False
    for names in config.get("required_checks", {}).values():
        for required in names:
            if required_check_matches(name, required):
                return True
    return False


def _audit_payload(comment: Mapping) -> dict:
    from .a38_guard import GuardError
    try:
        data = json.loads(comment["body"].split("```json\n", 1)[1].split("\n```", 1)[0])
    except (ValueError, IndexError, TypeError) as exc:
        raise GuardError("invalid bot lifecycle audit comment") from exc
    if not isinstance(data, dict):
        raise GuardError("invalid bot lifecycle audit record")
    return data


def _own_record(api: Any, assessment: Any, marker: str) -> tuple[Mapping | None, dict]:
    from .a38_guard import collect_comments
    own_id, _ = api.resolve_own_user()
    comments = collect_comments(api, assessment.repo, assessment.pr)
    records = [c for c in comments if _field(c, "user", "id") == own_id
               and str(c.get("body", "")).startswith(marker + "\n")]
    if not records:
        return None, {}
    comment = max(records, key=lambda c: c["id"])
    return comment, _audit_payload(comment)


def _save_record(api: Any, assessment: Any, marker: str, record: dict,
                 en: str, de: str, *, en_title: str, de_title: str,
                 create: bool = False,
                 existing: Mapping | None = None) -> dict:
    from .a38_guard import GuardError
    if create:
        existing = None
    elif not (isinstance(existing, Mapping) and type(existing.get("id")) is int):
        existing, _ = _own_record(api, assessment, marker)
    body = (f"{marker}\nEN:\n{en_title}\n{en}\n\nDE:\n{de_title}\n{de}\n\n<details>\n<summary>Details</summary>\n\n"
            + "```json\n" + json.dumps(record, indent=2, sort_keys=True) + "\n```\n\n</details>")
    if existing and existing.get("body") == body:
        return existing
    path = (f"/repos/{assessment.repo}/issues/comments/{existing['id']}" if existing
            else f"/repos/{assessment.repo}/issues/{assessment.pr}/comments")
    status, data, _ = api.request("PATCH" if existing else "POST", path, body={"body": body}, retry=False)
    if not 200 <= status < 300:
        raise GuardError(f"bot lifecycle audit comment HTTP {status}")
    assessment.writes.append("lifecycle:comment")
    if existing is not None:
        if isinstance(existing, dict):
            existing["body"] = body
        return existing
    if not isinstance(data, Mapping) or type(data.get("id")) is not int:
        raise GuardError("bot lifecycle audit comment missing id")
    return data


def _last_parenthetical_suffix(reason: str) -> str | None:
    if reason.endswith(")") and " (" in reason:
        return reason.rsplit(" (", 1)[1][:-1]
    return None


def _join_en_phrases(parts: list[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def _join_de_phrases(parts: list[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return f"{parts[0]} und {parts[1]}"
    return ", ".join(parts[:-1]) + f" und {parts[-1]}"


def is_draft_hold_reason(reason: object) -> bool:
    """True for a reason that reports a human draft hold, not a CI failure."""
    return isinstance(reason, str) and (
        reason.startswith(_DRAFT_HELD_PREFIX)
        or reason in {_DRAFT_HOLD_UNAVAILABLE, _DRAFT_HOLD_PENDING}
    )


def _draft_hold_state(
    status: str,
    hold: Any,
    *,
    current_head: str,
    first_head: str,
    first_created_at: str,
) -> tuple[str, str]:
    """Classify a load_draft_hold result into a state and a visible reason.

    A hold is released by a first-run review record that names the current
    head exactly, not a markdown-only ancestor, and was created strictly
    after it. ``unavailable`` fails closed while the pull is draft and blocks
    a Ready mutation. ``pending`` means the newest relevant timeline event is
    Ready while the pull is draft, so the timeline has not caught up; it
    blocks a Ready mutation too.
    """
    if status == "unavailable":
        return "unavailable", _DRAFT_HOLD_UNAVAILABLE
    if status == "pending":
        return "pending", _DRAFT_HOLD_PENDING
    if status != "ok" or hold is None:
        return "none", ""
    named_at = _utc(first_created_at) if first_created_at else None
    held_at = _utc(hold.created_at)
    released = (
        bool(first_head)
        and first_head == current_head
        and named_at is not None
        and held_at is not None
        and named_at > held_at
    )
    if released:
        return "none", ""
    return "active", f"{_DRAFT_HELD_PREFIX}{hold.login}"


def _guard_drafted(record: Mapping, *, head: str, base: str) -> bool:
    """True when this record says the guard drafted this head and base.

    An applied draft is the direct evidence. A held record carries that
    evidence forward when the timeline became unreadable before a later run.
    A planned record carries it forward when an intended Ready transition was
    aborted before the mutation.
    """
    if record.get("head") != head or record.get("base") != base:
        return False
    if record.get("phase") == "applied" and record.get("state") == "draft":
        return True
    return (
        record.get("phase") in {"held", "planned"}
        and record.get("guard_drafted") is True
    )


def _review_heads(assessment: Any) -> list[str]:
    """Distinct heads named by the review runs the gate selected."""
    heads: list[str] = []
    for value in (
        getattr(assessment, "review_first_head", "") or "",
        getattr(assessment, "review_second_head", "") or "",
    ):
        if isinstance(value, str) and value and value not in heads:
            heads.append(value)
    return heads


def _review_returns_ready_to_draft(reasons: Sequence[str]) -> bool:
    """True when a review or draft-hold cause must return Ready to Draft."""
    return any(
        reason in {LIFECYCLE_REASON, BLOCKING_REVIEW_REASON, SECOND_REVIEW_MISSING}
        or is_draft_hold_reason(reason)
        for reason in reasons
    )


def _note_review(reasons: list[str], assessment: Any) -> None:
    """Enforce-only. A missing review or blocking defects return Ready to Draft.

    A write hold must not keep Ready through these reasons. Blocking defects
    do not also claim that the completion comment is missing. When the only
    review cause is ``second review comment missing``, that string is kept
    and is not rewritten as ``Review completion missing``. A stale or
    wrong-head reason is kept as text so the lifecycle comment can name both
    heads.
    """
    if assessment.mode != "enforce" or assessment.review_ok:
        return
    review_reasons = getattr(assessment, "review_reasons", None)
    listed = list(review_reasons) if isinstance(review_reasons, list) else []
    for reason in listed:
        if (
            is_stale_review_reason(reason) or is_wrong_head_reason(reason)
        ) and reason not in reasons:
            reasons.insert(0, reason)
    if SECOND_REVIEW_MISSING in listed and SECOND_REVIEW_MISSING not in reasons:
        reasons.insert(0, SECOND_REVIEW_MISSING)
    if BLOCKING_REVIEW_REASON in listed and BLOCKING_REVIEW_REASON not in reasons:
        reasons.insert(0, BLOCKING_REVIEW_REASON)
    others = [
        reason
        for reason in listed
        if reason not in {BLOCKING_REVIEW_REASON, SECOND_REVIEW_MISSING}
    ]
    if (others or not listed) and LIFECYCLE_REASON not in reasons:
        reasons.insert(0, LIFECYCLE_REASON)


def visible_transition_titles(record: Mapping) -> tuple[str, str]:
    """Return the EN and DE title lines for an applied lifecycle comment."""
    if record["state"] == "draft":
        return ("Back to draft", "Zurück auf Entwurf")
    reasons = record["reasons"]
    if isinstance(reasons, list) and reasons:
        return ("Ready despite blockers", "Bereit trotz Hindernissen")
    return ("Ready for review", "Bereit zum Review")


_ONE_REVIEW_EXCEPTION_EN = (
    "One review is enough only when the pull request opener is listed in "
    "one_review_authors in the trusted .github/pr-guard.json on the default branch. "
    "A missing file, a missing key, or an empty list keeps two reviews required. "
    "An entry that exists only on the pull request head does not count."
)
_ONE_REVIEW_EXCEPTION_DE = (
    "Ein Review reicht nur, wenn der PR-Eröffner in one_review_authors der "
    "vertrauenswürdigen .github/pr-guard.json auf dem Default-Branch steht. "
    "Fehlt die Datei, der Schlüssel, oder ist die Liste leer, bleiben zwei Reviews Pflicht. "
    "Ein Eintrag nur im PR-Head zählt nicht."
)


def _with_one_review_exception(en: str, de: str) -> tuple[str, str]:
    return f"{en} {_ONE_REVIEW_EXCEPTION_EN}", f"{de} {_ONE_REVIEW_EXCEPTION_DE}"


def _review_head_sentences(record: Mapping) -> tuple[list[str], list[str]]:
    """Name both heads for a stale record, a wrong-head record, and a
    markdown-only ancestor.

    Stale and wrong-head reasons carry both short heads already, so one
    sentence per such record head is enough. The wrong-head sentence is also
    for a draft record. The markdown-only sentence is only for a Ready
    record, where the relaxed rule is the reason the record still counts.
    """
    en: list[str] = []
    de: list[str] = []
    raw_reasons = record.get("reasons")
    reasons = raw_reasons if isinstance(raw_reasons, list) else []
    seen: set[str] = set()
    for reason in reasons:
        heads = stale_review_heads(reason)
        if heads is not None:
            record_head, current_head = heads
            if record_head in seen:
                continue
            seen.add(record_head)
            en.append(
                f"The review record names `{record_head}`, but the current head "
                f"`{current_head}` changes more than markdown files after it."
            )
            de.append(
                f"Der Review-Nachweis nennt `{record_head}`, aber der aktuelle Head "
                f"`{current_head}` ändert danach mehr als Markdown-Dateien."
            )
            continue
        wrong = wrong_review_heads(reason)
        if wrong is None:
            continue
        record_head, current_head = wrong
        if record_head in seen:
            continue
        seen.add(record_head)
        en.append(
            f"The review record names `{record_head}`, which is not a commit of this "
            f"pull request at the current head `{current_head}`; post a new review "
            "for the current head."
        )
        de.append(
            f"Der Review-Nachweis nennt `{record_head}`, das ist kein Commit dieses "
            f"Pull Requests am aktuellen Head `{current_head}`; für den aktuellen "
            "Head einen neuen Review posten."
        )
    if record.get("state") != "ready":
        return en, de
    current = record.get("head")
    if not isinstance(current, str) or not current:
        return en, de
    raw_heads = record.get("review_heads")
    heads = raw_heads if isinstance(raw_heads, list) else []
    for head in heads:
        if not isinstance(head, str) or not head or head == current or head in seen:
            continue
        seen.add(head)
        en.append(
            f"The review record names `{head[:12]}`; the current head "
            f"`{current[:12]}` changes only markdown files after it, so the "
            "record still counts."
        )
        de.append(
            f"Der Review-Nachweis nennt `{head[:12]}`; der aktuelle Head "
            f"`{current[:12]}` ändert danach nur Markdown-Dateien, daher zählt "
            "der Nachweis weiter."
        )
    return en, de


def _append_review_head_sentences(
    en: str, de: str, record: Mapping
) -> tuple[str, str]:
    extra_en, extra_de = _review_head_sentences(record)
    if extra_en:
        en = f"{en} {' '.join(extra_en)}"
    if extra_de:
        de = f"{de} {' '.join(extra_de)}"
    return en, de


def visible_transition_sentences(
    record: Mapping, write_ready_reason: str = "", *, one_review: bool = False
) -> tuple[str, str]:
    """Return the visible EN and DE sentences for an applied lifecycle comment.

    Names only the blockers present in record['reasons']. Never uses 'or'/'oder'
    to join CI and merge conflicts. The blocker text is one sentence per language.
    The green restore, and any sentence that names a missing second review
    comment, then states the one-review exception. ``one_review`` is true only
    when this opener is listed in one_review_authors on the trusted
    default-branch file. A missing file, a missing key, or an empty list keeps
    two reviews required. An entry that exists only on the pull request head
    does not count.
    """
    raw = record.get("reasons")
    reasons = list(raw) if isinstance(raw, list) else []
    draft = record.get("state") == "draft"
    if not draft and not reasons:
        if one_review:
            en = (
                "Required CI is green, the review completion is present, "
                "and no merge conflicts exist; this pull request is ready for review "
                "because this pull request opener is listed in one_review_authors."
            )
            de = (
                "Die Required CI ist grün, der Review-Abschluss liegt vor "
                "und es gibt keine Merge-Konflikte; dieser Pull Request ist bereit "
                "zum Review, weil dieser PR-Eröffner in one_review_authors steht."
            )
        else:
            en = (
                "Required CI is green, the review completion is present, "
                "and no merge conflicts exist; this pull request is ready for review. "
                "Two review comments are required."
            )
            de = (
                "Die Required CI ist grün, der Review-Abschluss liegt vor "
                "und es gibt keine Merge-Konflikte; dieser Pull Request ist bereit "
                "zum Review. Zwei Review-Kommentare sind Pflicht."
            )
        en, de = _with_one_review_exception(en, de)
        return _append_review_head_sentences(en, de, record)

    conflicts = "Merge conflicts" in reasons
    review_missing = LIFECYCLE_REASON in reasons
    second_missing = SECOND_REVIEW_MISSING in reasons
    blocking = BLOCKING_REVIEW_REASON in reasons
    ci_reasons = [
        r
        for r in reasons
        if r not in {
            "Merge conflicts",
            LIFECYCLE_REASON,
            BLOCKING_REVIEW_REASON,
            SECOND_REVIEW_MISSING,
        }
        and not is_draft_hold_reason(r)
        and not is_stale_review_reason(r)
        and not is_wrong_head_reason(r)
    ]

    missing = any(
        isinstance(r, str) and r.startswith("Missing required CI:") for r in ci_reasons
    )
    statuses: set[str] = set()
    non_a38_statuses: set[str] = set()
    a38 = False
    for reason in ci_reasons:
        if not isinstance(reason, str):
            continue
        if "A38 / report (" in reason:
            a38 = True
        suffix = _last_parenthetical_suffix(reason)
        if suffix is not None:
            statuses.add(suffix)
            if "A38 / report (" not in reason:
                non_a38_statuses.add(suffix)

    en_parts: list[str] = []
    de_parts: list[str] = []
    if conflicts:
        en_parts.append("merge conflicts exist")
        de_parts.append("Merge-Konflikte bestehen")
    if review_missing:
        en_parts.append("the review completion is missing or invalid")
        de_parts.append("der Review-Abschluss fehlt oder ungültig ist")
    if second_missing:
        en_parts.append("the second review comment is missing")
        de_parts.append("der zweite Review-Kommentar fehlt")
    if blocking:
        en_parts.append("the second review found defects that must be fixed")
        de_parts.append("der zweite Review Mängel gefunden hat, die behoben werden müssen")
    held_by = next(
        (
            r[len(_DRAFT_HELD_PREFIX):]
            for r in reasons
            if isinstance(r, str) and r.startswith(_DRAFT_HELD_PREFIX)
        ),
        None,
    )
    if held_by:
        en_parts.append(f"{held_by} set this pull request to draft")
        de_parts.append(f"{held_by} diesen Pull Request auf Entwurf gesetzt hat")
    if _DRAFT_HOLD_UNAVAILABLE in reasons:
        en_parts.append(
            "the guard cannot read who set this pull request to draft"
        )
        de_parts.append(
            "der Guard nicht lesen kann, wer diesen Pull Request auf Entwurf gesetzt hat"
        )
    if _DRAFT_HOLD_PENDING in reasons:
        en_parts.append("the human draft hold is not yet settled")
        de_parts.append("der menschliche Entwurf-Halt noch nicht geklärt ist")

    ci_en: list[str] = []
    ci_de: list[str] = []
    if missing:
        ci_en.append("required CI is missing")
        ci_de.append("erforderliche CI fehlt")
    if "action_required" in statuses:
        ci_en.append("CI is waiting for approval")
        ci_de.append("die CI auf Freigabe wartet")
    if statuses & {"queued", "waiting", "in_progress", "pending"}:
        ci_en.append("CI is still running")
        ci_de.append("die CI noch läuft")
    if "cancelled" in non_a38_statuses:
        ci_en.append("CI was cancelled")
        ci_de.append("die CI abgebrochen wurde")
    if non_a38_statuses & {"failure", "failed", "timed_out", "error"}:
        ci_en.append("CI failed")
        ci_de.append("die CI fehlgeschlagen ist")
    if a38:
        ci_en.append("A38 is not green")
        ci_de.append("A38 nicht grün ist")
    if ci_reasons and not ci_en:
        ci_en.append("CI is not green")
        ci_de.append("die CI nicht grün ist")

    en_parts.extend(ci_en)
    de_parts.extend(ci_de)

    if not en_parts:
        en_clause = "the readiness conditions are no longer met"
        de_clause = "die Voraussetzungen für Ready nicht mehr erfüllt sind"
    else:
        en_clause = _join_en_phrases(en_parts)
        de_clause = _join_de_phrases(de_parts)

    if draft:
        en = f"This pull request is back in Draft because {en_clause}."
        de = f"Dieser Pull Request steht wieder auf Draft, weil {de_clause}."
    elif write_ready_reason == "author has write":
        en = (
            f"The author has write; this pull request is ready for review "
            f"even though {en_clause}."
        )
        de = (
            f"Der Autor hat Write; dieser Pull Request ist bereit zum Review, "
            f"auch wenn {de_clause}."
        )
    else:
        en = (
            f"A write collaborator marked Ready; this pull request is ready for review "
            f"even though {en_clause}."
        )
        de = (
            f"Ein Write-Collaborator hat Ready gesetzt; dieser Pull Request ist bereit "
            f"zum Review, auch wenn {de_clause}."
        )
    if second_missing:
        en, de = _with_one_review_exception(en, de)
    return _append_review_head_sentences(en, de, record)


def _complete_transition_comment(
    api: Any, assessment: Any, record: dict, *, one_review: bool = False
) -> None:
    en, de = visible_transition_sentences(
        record,
        write_ready_reason=getattr(assessment, "write_ready_reason", "") or "",
        one_review=one_review,
    )
    en_title, de_title = visible_transition_titles(record)
    _save_record(
        api, assessment, STATE_MARKER, {**record, "phase": "applied"}, en, de,
        en_title=en_title, de_title=de_title,
    )


def _recorded_authorization_run_id(
    approved: Mapping,
    siblings: Sequence[Mapping],
    pr_number: int,
    *,
    allowed_shas: set[str] | None = None,
) -> int:
    path = approved["path"]
    allowed = allowed_shas if allowed_shas is not None else {approved.get("head_sha")}
    candidates: list[Mapping] = []
    for run in siblings:
        run_path = run.get("path")
        run_id = run.get("id")
        if not isinstance(run_path, str) or not isinstance(path, str):
            continue
        if type(run_id) is not int or run_id <= 0:
            continue
        if run_path != path:
            continue
        if run.get("head_sha") not in allowed:
            continue
        links = run.get("pull_requests")
        if isinstance(links, list) and links and not any(
            _field(p, "number") == pr_number for p in links
        ):
            continue
        candidates.append(run)
    approved_key = (_timestamp(approved.get("created_at")), approved["id"])
    if not candidates:
        return approved["id"]
    newest = max(
        candidates,
        key=lambda item: (_timestamp(item.get("created_at")), item["id"]),
    )
    if (_timestamp(newest.get("created_at")), newest["id"]) <= approved_key:
        return approved["id"]
    conclusion = newest.get("conclusion")
    if (
        newest.get("status") == "completed"
        and isinstance(conclusion, str)
        and conclusion != "action_required"
    ):
        return newest["id"]
    return approved["id"]


def record_workflow_approval(api: Any, assessment: Any, run: Mapping, *, create: bool = True,
                             existing: Mapping | None = None,
                             recorded_run_id: int | None = None) -> dict:
    """Persist a successful CI authorization before the next mutation."""
    if recorded_run_id is None:
        stored = run["id"]
    else:
        from .a38_guard import GuardError
        if type(recorded_run_id) is not int or recorded_run_id <= 0:
            raise GuardError("recorded authorization run id invalid")
        stored = recorded_run_id
    invocation_comment = getattr(assessment, "_auth_comment", None)
    if existing is None and isinstance(invocation_comment, Mapping):
        existing = invocation_comment
        create = False
    if existing is not None:
        previous = _audit_payload(existing)
    else:
        _, previous = _own_record(api, assessment, AUTH_MARKER)
    identity = {"repo": assessment.repo, "pr": assessment.pr,
                "head": assessment.head_sha, "base": assessment.base_sha}
    runs = previous.get("runs", []) if all(previous.get(k) == v for k, v in identity.items()) else []
    runs = [r for r in runs if r.get("workflow") != run["path"]]
    runs.append({"run_id": stored, "workflow": run["path"]})
    saved = _save_record(api, assessment, AUTH_MARKER, {**identity, "runs": runs},
                         "I have authorized the recorded CI runs; their results are still pending.",
                         "Ich habe die dokumentierten CI-Läufe freigegeben; ihre Ergebnisse stehen noch aus.",
                         en_title="CI authorization", de_title="CI-Freigabe",
                         create=create, existing=existing)
    assessment._auth_comment = saved
    return saved


def record_workflow_cancel(api: Any, assessment: Any, run: Mapping, *, create: bool = True,
                           existing: Mapping | None = None) -> dict:
    """Persist a cancel whose POST returned 202, before the next one."""
    if existing is not None:
        previous = _audit_payload(existing)
    else:
        _, previous = _own_record(api, assessment, CANCEL_MARKER)
    identity = {"repo": assessment.repo, "pr": assessment.pr,
                "head": assessment.head_sha, "base": assessment.base_sha}
    runs = previous.get("runs", []) if all(previous.get(k) == v for k, v in identity.items()) else []
    runs = [r for r in runs if r.get("run_id") != run["id"]]
    runs.append({"run_id": run["id"], "workflow": run.get("path")})
    return _save_record(
        api, assessment, CANCEL_MARKER, {**identity, "runs": runs},
        "I cancelled waiting workflow runs that were superseded or not on the allowlist, so they no longer await approval.",
        "Ich habe wartende Workflow-Läufe abgebrochen, die überholt oder nicht auf der Allowlist sind, damit sie nicht weiter auf Freigabe warten.",
        en_title="CI runs cancelled", de_title="CI-Läufe abgebrochen",
        create=create, existing=existing,
    )


def _result_already_posted(api: Any, assessment: Any, runs: list[dict]) -> bool:
    from .a38_guard import collect_comments
    own_id, _ = api.resolve_own_user()
    comments = collect_comments(api, assessment.repo, assessment.pr)
    wanted = Counter((row["run_id"], row["conclusion"]) for row in runs)
    identity = {
        "repo": assessment.repo,
        "pr": assessment.pr,
        "head": assessment.head_sha,
        "base": assessment.base_sha,
    }
    for comment in comments:
        if _field(comment, "user", "id") != own_id:
            continue
        if not str(comment.get("body", "")).startswith(RESULT_MARKER + "\n"):
            continue
        previous = _audit_payload(comment)
        if any(previous.get(key) != value for key, value in identity.items()):
            continue
        previous_runs = previous.get("runs")
        if not isinstance(previous_runs, list):
            continue
        pairs: list[tuple[int, str]] = []
        valid = True
        for item in previous_runs:
            if not isinstance(item, Mapping):
                valid = False
                break
            run_id = item.get("run_id")
            conclusion = item.get("conclusion")
            if type(run_id) is not int or not isinstance(conclusion, str):
                valid = False
                break
            pairs.append((run_id, conclusion))
        if valid and Counter(pairs) == wanted:
            return True
    return False


def _latest_matching_auth_record(api: Any, assessment: Any) -> dict:
    # Newest own AUTH for this head/base. Do not fall back to an older match.
    from .a38_guard import collect_comments
    own_id, _ = api.resolve_own_user()
    comments = collect_comments(api, assessment.repo, assessment.pr)
    records = [c for c in comments if _field(c, "user", "id") == own_id
               and str(c.get("body", "")).startswith(AUTH_MARKER + "\n")]
    matches: list[tuple[Mapping, dict]] = []
    for comment in records:
        payload = _audit_payload(comment)
        if (
            payload.get("repo") != assessment.repo
            or payload.get("pr") != assessment.pr
            or payload.get("head") != assessment.head_sha
            or payload.get("base") != assessment.base_sha
        ):
            continue
        matches.append((comment, payload))
    if not matches:
        return {}
    return max(matches, key=lambda item: item[0]["id"])[1]


def note_authorized_run_results(api: Any, assessment: Any, *, dry_run: bool = False) -> list[dict]:
    """Post a new result comment once every run in the latest matching AUTH record has finished.

    Returns a one-element list, or [] when there is nothing to say.
    Status values: "waiting", "unread", "planned", "posted", "exists".
    """
    if assessment.closed or assessment.scope_decision == "exclude":
        return []
    payload = _latest_matching_auth_record(api, assessment)
    if not payload:
        return []
    auth_runs = payload.get("runs")
    if not isinstance(auth_runs, list) or not auth_runs:
        return []
    parsed: list[tuple[int, str]] = []
    for entry in auth_runs:
        if not isinstance(entry, Mapping):
            return [{"status": "unread"}]
        run_id = entry.get("run_id")
        workflow = entry.get("workflow")
        if type(run_id) is not int or not isinstance(workflow, str):
            return [{"status": "unread"}]
        parsed.append((run_id, workflow))
    fetched: list[tuple[int, str, int, Any]] = []
    for run_id, workflow in parsed:
        status, body, _ = api.request(
            "GET", f"/repos/{assessment.repo}/actions/runs/{run_id}", retry=False
        )
        fetched.append((run_id, workflow, status, body))
    for run_id, _workflow, status, body in fetched:
        if status != 200 or not isinstance(body, Mapping) or body.get("id") != run_id:
            return [{"status": "unread"}]
    runs: list[dict] = []
    for run_id, workflow, _status, body in fetched:
        conclusion = body.get("conclusion")
        if (
            body.get("status") != "completed"
            or not isinstance(conclusion, str)
            or conclusion not in _FINISHED_CONCLUSIONS
        ):
            return [{"status": "waiting"}]
        runs.append({
            "run_id": run_id,
            "workflow": workflow,
            "status": "completed",
            "conclusion": conclusion,
        })
    runs.sort(key=lambda row: row["run_id"])
    if _result_already_posted(api, assessment, runs):
        return [{"status": "exists", "runs": runs}]
    if dry_run:
        return [{"status": "planned", "runs": runs}]
    if all(row["conclusion"] == "success" for row in runs):
        en = "The recorded CI runs finished successfully."
        de = "Die dokumentierten CI-Läufe sind erfolgreich abgeschlossen."
        en_title = "CI succeeded"
        de_title = "CI erfolgreich"
    else:
        en = "The recorded CI runs finished; not every run succeeded."
        de = "Die dokumentierten CI-Läufe sind abgeschlossen; nicht jeder Lauf war erfolgreich."
        en_title = "CI finished with failures"
        de_title = "CI mit Fehlern abgeschlossen"
    record = {
        "repo": assessment.repo,
        "pr": assessment.pr,
        "head": assessment.head_sha,
        "base": assessment.base_sha,
        "runs": runs,
    }
    _save_record(
        api, assessment, RESULT_MARKER, record, en, de,
        en_title=en_title, de_title=de_title, create=True,
    )
    return [{"status": "posted", "runs": runs}]


def _is_guard_workflow_path(path: str) -> bool:
    normalized = path
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return posixpath.basename(normalized) == "a38-guard.yml"


def _is_human_user(value: Any) -> bool:
    return isinstance(value, Mapping) and value.get("type") == "User"


def _is_manual_run(run: Mapping) -> bool:
    event = run.get("event")
    if event not in _MANUAL_EVENTS:
        return False
    path = run.get("path")
    if not isinstance(path, str) or _is_guard_workflow_path(path):
        return False
    if not _is_human_user(run.get("triggering_actor")):
        return False
    attempt = run.get("run_attempt")
    if type(attempt) is int and attempt >= 2:
        return True
    if event in {"workflow_dispatch", "repository_dispatch"}:
        return True
    actor_id = _field(run, "actor", "id")
    trig_id = _field(run, "triggering_actor", "id")
    return type(actor_id) is int and type(trig_id) is int and actor_id != trig_id


def _manual_actor(run: Mapping) -> tuple[str, int | None, str, str]:
    trig = run.get("triggering_actor")
    login = trig.get("login") if isinstance(trig, Mapping) else None
    if (
        _is_human_user(trig)
        and isinstance(login, str)
        and _GITHUB_LOGIN.match(login)
    ):
        ident = trig.get("id")
        named = f"@{login}"
        return login, ident if type(ident) is int else None, named, named
    return "", None, "an administrator", "einem Administrator"


def _belongs_to_assessment(run: Mapping, assessment: Any) -> bool:
    head = run.get("head_sha")
    if head is not None and head != assessment.head_sha:
        return False
    links = run.get("pull_requests")
    if isinstance(links, list) and links:
        if len(links) != 1 or not isinstance(links[0], Mapping):
            return False
        if links[0].get("number") != assessment.pr:
            return False
    return True


def _latest_manual_paths(runs: list[Mapping], assessment: Any) -> dict[str, Mapping]:
    latest: dict[str, Mapping] = {}
    for run in runs:
        if run.get("event") not in _MANUAL_EVENTS:
            continue
        if not _belongs_to_assessment(run, assessment):
            continue
        path = run.get("path")
        if not isinstance(path, str):
            continue
        key = (_timestamp(run.get("created_at")), run["id"])
        previous = latest.get(path)
        if previous is None or key > (_timestamp(previous.get("created_at")), previous["id"]):
            latest[path] = run
    return latest


def _own_identity_exists(api: Any, assessment: Any, marker: str, identity: Mapping) -> bool:
    from .a38_guard import collect_comments
    own_id, _ = api.resolve_own_user()
    comments = collect_comments(api, assessment.repo, assessment.pr)
    for comment in comments:
        if _field(comment, "user", "id") != own_id:
            continue
        if not str(comment.get("body", "")).startswith(marker + "\n"):
            continue
        previous = _audit_payload(comment)
        if all(previous.get(key) == value for key, value in identity.items()):
            return True
    return False


def note_manual_workflow_activation(
    api: Any, assessment: Any, *, dry_run: bool = False
) -> list[dict[str, Any]]:
    """Post one informational EN/DE comment when current-head CI was started by a human."""
    if assessment.closed or assessment.scope_decision == "exclude":
        return []
    inventory = _runs(api, assessment.repo, assessment.head_sha, event=None)
    latest = _latest_manual_paths(inventory, assessment)
    manuals = [run for run in latest.values() if _is_manual_run(run)]
    if not manuals:
        return []
    manuals.sort(key=lambda run: (_timestamp(run.get("created_at")), run["id"]), reverse=True)
    newest = manuals[0]
    actor_login, actor_id, en_name, de_name = _manual_actor(newest)
    runs = [{"run_id": run["id"], "workflow": run["path"]} for run in manuals]
    identity = {
        "repo": assessment.repo,
        "pr": assessment.pr,
        "head": assessment.head_sha,
        "base": assessment.base_sha,
    }
    result = {"status": "exists", "actor_login": actor_login, "runs": runs}
    if _own_identity_exists(api, assessment, MANUAL_MARKER, identity):
        return [result]
    if dry_run:
        result["status"] = "planned"
        return [result]
    record = {**identity, "actor_login": actor_login, "actor_id": actor_id, "runs": runs}
    _save_record(
        api,
        assessment,
        MANUAL_MARKER,
        record,
        f"The workflows were started manually by {en_name}.",
        f"Die Workflows wurden von {de_name} manuell aktiviert.",
        en_title="CI started manually",
        de_title="CI manuell gestartet",
        create=True,
    )
    assessment.writes.append("workflow:manual-comment")
    result["status"] = "posted"
    return [result]


def _checks(api: Any, repo: str, head: str) -> list[Mapping]:
    from .a38_guard import GuardError
    result: list[Mapping] = []
    total = None
    for page in range(1, 11):
        data = api.get_json(f"/repos/{repo}/commits/{head}/check-runs?filter=latest&per_page=100&page={page}")
        count = _field(data, "total_count")
        batch = _field(data, "check_runs")
        if (type(count) is not int or not 0 <= count < 1000
                or (total is not None and count != total)
                or not isinstance(batch, list) or any(not isinstance(c, Mapping) for c in batch)):
            raise GuardError("CI check inventory invalid, changed, or exceeds bound")
        total = count
        result.extend(batch)
        ids = [c.get("id") for c in result]
        if any(type(i) is not int or i <= 0 for i in ids) or len(set(ids)) != len(ids):
            raise GuardError("CI check inventory has invalid or duplicate IDs")
        if len(result) == total:
            return result
        if len(result) > total or not batch:
            raise GuardError("CI check inventory incomplete")
    raise GuardError("CI check inventory exceeds page bound")


def _workflow_run_never_started(
    api: Any, repo: str, run: Mapping, *, missing_ok: bool = False
) -> bool:
    from .a38_guard import GuardError
    run_id = run.get("id")
    if type(run_id) is not int or run_id <= 0:
        raise GuardError("workflow job inventory invalid")
    status, body, _ = api.request(
        "GET", f"/repos/{repo}/actions/runs/{run_id}/jobs"
    )
    if missing_ok and status == 404:
        return False
    if status != 200 or not isinstance(body, Mapping):
        raise GuardError("workflow job inventory invalid")
    total_count = body.get("total_count")
    jobs = body.get("jobs")
    if type(total_count) is not int or total_count < 0 or not isinstance(jobs, list):
        raise GuardError("workflow job inventory invalid")
    if total_count == 0:
        if jobs:
            raise GuardError("workflow job inventory invalid")
        return True
    return False


def _unstarted_non_allowlisted_hold(
    api: Any,
    assessment: Any,
    run: Mapping,
    *,
    required: set[str],
    approval_allowlist: frozenset[str] | None,
) -> bool:
    """The narrower Ready rule: this hold is not the result Ready compares."""
    path = run.get("path")
    if not isinstance(path, str) or path in required:
        return False
    if approval_allowlist is None or path in approval_allowlist:
        return False
    if run.get("conclusion") not in {"action_required", "cancelled"}:
        return False
    return _workflow_run_never_started(api, assessment.repo, run)


DISPLAY_APP = 6080269
DISPLAY_SLUG = "dfx-agent"
"""The one App of DFX Agent, whose check runs show dispatched runs on the page of a pull request (ADR-3794)."""
LIGHT_STATUS = "agent/light-checks"
"""The status in which the hub of agent.dfx.swiss shows the state of the light checks (`agent_hub.pulls.derive`): it
repeats what the workflow runs above say, up to a minute later, so it is no check and never blocks Ready."""
HUB_STATUSES = frozenset({"agent/hub", LIGHT_STATUS})
"""The hub's own statuses (`agent_hub.pulls.derive.HUB_STATUSES`). `agent/hub` is `success` whatever it explains."""


def _display(check: Mapping) -> bool:
    """A check run of the App that only shows a run or the light checks (ADR-3794): what it shows is judged by the
    workflow runs, so it is no check; never where its suite names another App. The App's verdicts are named
    `agent/<name>`."""
    app, suite = check.get("app"), check.get("check_suite")
    of_suite = suite.get("app") if isinstance(suite, Mapping) else None
    name = str(check.get("name")).strip().lower()
    own = isinstance(app, Mapping) and app.get("id") == DISPLAY_APP and app.get("slug") in (None, DISPLAY_SLUG)
    if isinstance(of_suite, Mapping):
        own = own and of_suite.get("id") in (None, DISPLAY_APP) and of_suite.get("slug") in (None, DISPLAY_SLUG)
    return own and (name == LIGHT_STATUS or not name.startswith("agent/"))


def _poster(check: Mapping) -> tuple:
    """Whose run of its name a newer one replaces: the runs of one App. A run that does not prove its App (the ID or the
    slug of the one App beside another, or no ID at all, `agent_hub.dfx_app.display.apart`) stands for itself."""
    app, suite = check.get("app"), check.get("check_suite")
    of_suite = suite.get("app") if isinstance(suite, Mapping) else None
    named = [(part.get("id"), part.get("slug")) for part in (app, of_suite) if isinstance(part, Mapping) and part]
    if any(ident == DISPLAY_APP or slug == DISPLAY_SLUG for ident, slug in named):
        proven = all(ident in (None, DISPLAY_APP) and slug in (None, DISPLAY_SLUG) for ident, slug in named)
    else:
        proven = any(ident is not None for ident, _ in named)
    if not proven:
        return ("run", check.get("id"))
    return ("app", next((ident for ident, _ in named if ident is not None), DISPLAY_APP))


def _skipped_run(run: Mapping) -> bool:
    """A completed workflow run that GitHub concluded `skipped`: no job of it ran."""
    return run.get("status") == "completed" and run.get("conclusion") == "skipped"


def ci_state(
    api: Any,
    assessment: Any,
    config: Mapping,
    pull: Mapping | None = None,
    *,
    approval_allowlist: frozenset[str] | None = None,
) -> tuple[list[str], dict[str, Mapping]]:
    """Missing, waiting, running and failed required workflows all block Ready.

    While workflow approval is enabled, a hold that is not required, not
    allowlisted, and never started a job does not block Ready and does not
    hide an older same-head result of that workflow. A hold approved earlier
    in this reconcile is already queued and is judged as still going when
    its SHA is the current head or the merge commit. An older commit of the
    branch is not part of this inventory. A run whose head repository is not
    this pull request's head repository is not either. A merge-commit run
    that does not name a head repository fails closed. When this pull request
    does not name its fork, a merge-commit run that names a repository is
    excluded. Check runs and commit statuses are read for the current head
    and for the merge commit when that SHA differs. A check that is not
    success on either SHA blocks. A success on one SHA does not hide a
    non-success of the same name on the other. The newest remaining run is judged
    by the existing rule: success is green, and failure, timeout,
    cancellation after a job started, and a run that is still going are not.
    Required workflows, allowlisted workflows, and the same hold while
    approval is disabled still block. A run GitHub concluded skipped (no
    job ran, e.g. a label the workflow ignores) neither decides nor hides
    an older run of the same workflow that did run.
    """
    from .a38_guard import GuardError
    required = set(config["required_workflows"])
    labels = {_field(label, "name") for label in (pull or {}).get("labels", [])}
    for condition in config.get("conditional_workflows", []):
        if assessment.base_ref in condition["base_branches"] or labels.intersection(condition["labels_any"]):
            required.add(condition["workflow"])
    allowed_shas = {assessment.head_sha}
    runs = _runs(api, assessment.repo, assessment.head_sha, event=None)
    merge = pull.get("merge_commit_sha") if isinstance(pull, Mapping) else None
    if isinstance(merge, str) and merge not in {"", assessment.head_sha}:
        allowed_shas.add(merge)
        runs = _merge_listed_runs(runs, _runs(api, assessment.repo, merge, event=None))
    latest: dict[str, Mapping] = {}
    ignored_suites = set()
    superseded_suites = set()
    by_path: dict[str, list[Mapping]] = {}
    for run in runs:
        if run.get("head_sha") not in allowed_shas:
            raise GuardError("CI workflow inventory contains another head")
        if not _counts_for_ready_inventory(run, pull if isinstance(pull, Mapping) else None, assessment.head_sha):
            continue
        path = run.get("path")
        if not isinstance(path, str):
            raise GuardError("CI workflow inventory lacks a workflow path")
        # Synthetic start-failure run; not a real workflow path, so config cannot ignore it.
        if path == "BuildFailed" and run.get("conclusion") == "startup_failure":
            ignored_suites.add(run.get("check_suite_id"))
            continue
        if path in config["ignored_workflows"]:
            ignored_suites.add(run.get("check_suite_id"))
            continue
        # The head SHA can belong to several PRs; an explicit foreign PR link
        # cannot provide evidence for this one. Empty private-fork links remain
        # usable for observation, but never establish authorization ownership.
        links = run.get("pull_requests")
        if isinstance(links, list) and links and not any(_field(p, "number") == assessment.pr for p in links):
            continue
        by_path.setdefault(path, []).append(run)
    for path, path_runs in by_path.items():
        path_runs.sort(
            key=lambda run: (_timestamp(run.get("created_at")), run["id"]),
            reverse=True,
        )
        deciding = None
        for index, run in enumerate(path_runs):
            if deciding is not None:
                superseded_suites.add(run.get("check_suite_id"))
                continue
            # Skip a non-allowlisted never-started hold; the first other run decides.
            if _unstarted_non_allowlisted_hold(
                api, assessment, run,
                required=required, approval_allowlist=approval_allowlist,
            ):
                superseded_suites.add(run.get("check_suite_id"))
                continue
            # A run whose every job was skipped (an event the workflow ignores, for example a label it does not
            # react to) neither decides nor hides an older run of the same workflow and head that did run.
            if _skipped_run(run) and any(not _skipped_run(older) for older in path_runs[index + 1:]):
                superseded_suites.add(run.get("check_suite_id"))
                continue
            deciding = run
        if deciding is not None:
            latest[path] = deciding
    # Skipped/neutral/missing required checks are accepted when the PR file
    # inventory is independently README-only, markdown-only, or guard-docs-only.
    # Cancelled, failed, and pending required checks still block.
    accept_skipped_required = pull_is_guard_docs_only(
        api, assessment.repo, assessment.pr
    )
    reasons = [f"Missing required CI: {path}" for path in sorted(required) if path not in latest]
    for path, run in sorted(latest.items()):
        accepted = {"success"} if path in required else {"success", "skipped", "neutral"}
        if run.get("status") != "completed" or run.get("conclusion") not in accepted:
            reasons.append(f"CI not green: {path} ({run.get('conclusion') or run.get('status') or 'unknown'})")
    # An old run's check suite must not override the latest workflow result.
    excluded = (ignored_suites | superseded_suites) - {None}
    excluded -= {r.get("check_suite_id") for r in latest.values()}
    check_shas = [assessment.head_sha]
    if isinstance(merge, str) and merge not in {"", assessment.head_sha}:
        check_shas.append(merge)
    checks_by_sha: list[list[Mapping]] = []
    seen_check_ids: set[int] = set()
    for sha in check_shas:
        sha_checks = [check for check in _checks(api, assessment.repo, sha) if not _display(check)]
        for check in sha_checks:
            ident = check.get("id")
            if type(ident) is not int or ident in seen_check_ids:
                raise GuardError("CI check inventory has invalid or duplicate IDs")
            seen_check_ids.add(ident)
        checks_by_sha.append(sha_checks)
    checks = [check for sha_checks in checks_by_sha for check in sha_checks]
    accepted_required = (
        {"success", "skipped", "neutral"}
        if accept_skipped_required
        else {"success"}
    )
    passed_a38 = a38_passed_job_names(api, assessment, pull)
    for path in sorted(required):
        suite = _field(latest.get(path), "check_suite_id")
        for name in config.get("required_checks", {}).get(path, []):
            matches = [
                c for c in checks
                if suite is not None and _field(c, "check_suite", "id") == suite
                and required_check_matches(c.get("name"), name)
                and not (
                    c.get("conclusion") in {"skipped", "neutral"}
                    and is_unexpanded_github_expression(c.get("name"))
                )
            ]
            # Only a newer run of the same App replaces one, as below.
            latest_by_name: dict[tuple, Mapping] = {}
            for candidate in matches:
                check_name = candidate.get("name")
                if not isinstance(check_name, str):
                    continue
                key = (_poster(candidate), check_name)
                previous = latest_by_name.get(key)
                if previous is None or candidate.get("id", 0) > previous.get("id", 0):
                    latest_by_name[key] = candidate
            accepted = (
                {"success", "skipped", "neutral"}
                if a38_accepts_skipped_or_neutral(
                    name, "skipped", passed_names=passed_a38
                )
                else accepted_required
            )
            if not latest_by_name:
                if accept_skipped_required:
                    continue
                reasons.append(f"Required CI check not green: {path} / {name}")
                continue
            if any(
                check.get("status") != "completed" or check.get("conclusion") not in accepted
                for check in latest_by_name.values()
            ):
                reasons.append(f"Required CI check not green: {path} / {name}")
    for sha_checks in checks_by_sha:
        newest: dict[tuple, Mapping] = {}
        for check in sha_checks:
            if _field(check, "check_suite", "id") in excluded:
                continue
            key = (_poster(check), check.get("name"))
            if key not in newest or check["id"] > newest[key]["id"]:
                newest[key] = check
        for check in newest.values():
            name = check.get("name")
            conclusion = check.get("conclusion")
            # GitHub records a skipped placeholder when a matrix job never
            # instantiates (job-level ``if:`` false). Optional skipped jobs that
            # are not listed in required_checks are not failed tests. Pending,
            # cancelled, and failed independent checks still block. A success
            # on the other SHA does not hide a non-success here.
            if conclusion in {"skipped", "neutral"} and (
                is_unexpanded_github_expression(name)
                or not check_name_is_required(name, config)
                or accept_skipped_required
            ):
                continue
            # A workflow can intentionally skip individual conditional jobs while
            # succeeding overall. Standalone skipped required checks cannot establish green.
            suite = _field(check, "check_suite", "id")
            successful_suite = suite is not None and any(r.get("check_suite_id") == suite
                and r.get("status") == "completed" and (r.get("conclusion") == "success"
                    or (path not in required and r.get("conclusion") in {"skipped", "neutral"})) for path, r in latest.items())
            acceptable = check.get("conclusion") == "success" or (successful_suite and check.get("conclusion") in {"skipped", "neutral"})
            if check.get("status") != "completed" or not acceptable:
                reason = (
                    f"CI check not green: {check.get('name')} "
                    f"({check.get('conclusion') or check.get('status') or 'unknown'})"
                )
                if reason not in reasons:
                    reasons.append(reason)
    status_shas = [assessment.head_sha]
    if isinstance(merge, str) and merge not in {"", assessment.head_sha}:
        status_shas.append(merge)
    for sha in status_shas:
        statuses = api.paginate(f"/repos/{assessment.repo}/commits/{sha}/statuses")
        seen = set()
        for status in statuses:  # GitHub returns newest first within one commit.
            context = _field(status, "context")
            if not isinstance(context, str):
                raise GuardError("CI status inventory invalid")
            if context not in seen and context != LIGHT_STATUS and status.get("state") != "success":
                reason = f"CI status not green: {context} ({status.get('state') or 'unknown'})"
                if reason not in reasons:
                    reasons.append(reason)
            seen.add(context)
    return reasons, latest


class LifecycleDraftUnchanged(Exception):
    """GraphQL accepted convertToDraft but isDraft is still false."""


def _transition(api: Any, node: str, draft: bool) -> Mapping:
    from .a38_guard import GuardError
    operation = "convertPullRequestToDraft" if draft else "markPullRequestReadyForReview"
    query = ("mutation($id: ID!) { " + operation
             + "(input: {pullRequestId: $id}) { pullRequest { id isDraft headRefOid baseRefOid } } }")
    status, data, _ = api.request("POST", "/graphql", body={"query": query, "variables": {"id": node}}, retry=False)
    pull = _field(data, "data", operation, "pullRequest")
    errors = _field(data, "errors")
    detail = ""
    if isinstance(errors, list) and errors and isinstance(errors[0], Mapping):
        detail = f": {errors[0].get('message') or 'graphql error'}"
    if status != 200 or errors or _field(pull, "id") != node:
        raise GuardError(f"PR lifecycle mutation failed (HTTP {status}){detail}")
    got = _field(pull, "isDraft")
    if got is not draft:
        if draft and got is False:
            raise LifecycleDraftUnchanged
        if not draft and got is True:
            raise GuardError(
                f"PR lifecycle mutation failed (HTTP {status}): isDraft unchanged; "
                "GITHUB_TOKEN needs contents: write for markPullRequestReadyForReview"
            )
        raise GuardError(f"PR lifecycle mutation failed (HTTP {status}): isDraft={got!r}")
    return pull


def _has_merge_conflicts(api: Any, pull: Mapping) -> bool:
    from .a38_guard import GuardError
    mergeable = pull.get("mergeable")
    if mergeable is False:
        return True
    if mergeable is True:
        return False
    node = pull.get("node_id")
    if not isinstance(node, str):
        raise GuardError("PR lifecycle mergeable query failed: node_id missing")
    query = "query($id: ID!) { node(id: $id) { ... on PullRequest { mergeable } } }"
    status, data, _ = api.request("POST", "/graphql", body={"query": query, "variables": {"id": node}}, retry=False)
    errors = _field(data, "errors")
    detail = ""
    if isinstance(errors, list) and errors and isinstance(errors[0], Mapping):
        detail = f": {errors[0].get('message') or 'graphql error'}"
    if status != 200 or errors:
        raise GuardError(f"PR lifecycle mergeable query failed (HTTP {status}){detail}")
    return _field(data, "data", "node", "mergeable") == "CONFLICTING"


def reconcile_lifecycle(api: Any, assessment: Any, *, dry_run: bool = False) -> dict:
    from .a38_guard import (
        GuardError,
        assess_pull,
        fetch_pull,
        load_draft_hold,
        resolve_trusted_guard_config,
    )
    from .pr_guard_config import one_review_for
    if assessment.closed or not assessment.lifecycle_enabled:
        return {}
    if assessment.scope_decision == "exclude":
        return {}
    snap = fetch_pull(api, assessment.repo, assessment.pr)
    trusted = resolve_trusted_guard_config(api, snap)
    config = (trusted.config or {}).get("lifecycle")
    if not config or not config["enabled"]:
        return {}
    if snap.head_sha != assessment.head_sha or snap.base_sha != assessment.base_sha:
        raise GuardError("pull changed before lifecycle assessment")
    path = f"/repos/{assessment.repo}/pulls/{assessment.pr}"
    pull = api.get_json(path)
    if pull.get("state") != "open":
        return {}
    if type(pull.get("draft")) is not bool or not isinstance(pull.get("node_id"), str):
        raise GuardError("pull lifecycle state missing")
    if pull["draft"] and config["auto_ready"] and pull.get("mergeable") is None:
        pull = _await_mergeable(api, path, pull)
        if pull.get("state") != "open":
            return {}
        if type(pull.get("draft")) is not bool or not isinstance(
            pull.get("node_id"), str
        ):
            raise GuardError("pull lifecycle state missing")
        if (
            _field(pull, "head", "sha") != snap.head_sha
            or _field(pull, "base", "sha") != snap.base_sha
        ):
            raise GuardError("pull changed before lifecycle assessment")
    one_review = one_review_for(
        trusted.config if isinstance(trusted.config, Mapping) else None,
        snap.author_login,
    )
    guard_user_id, _guard_login = api.resolve_own_user()
    hold_status, draft_hold = load_draft_hold(
        api, assessment.repo, assessment.pr, guard_user_id=guard_user_id
    )
    first_head = getattr(assessment, "review_first_head", "") or ""
    first_created_at = getattr(assessment, "review_first_created_at", "") or ""
    hold_state, hold_reason = _draft_hold_state(
        hold_status,
        draft_hold,
        current_head=snap.head_sha,
        first_head=first_head if isinstance(first_head, str) else "",
        first_created_at=first_created_at if isinstance(first_created_at, str) else "",
    )
    draft_held = hold_state in {"active", "unavailable"} or (
        pull["draft"] and hold_state == "pending"
    )
    # Recover the explanatory comment if an earlier process died after the
    # mutation. The durable intent precedes it and never claims success early.
    previous_comment, previous = _own_record(api, assessment, STATE_MARKER)
    if (previous.get("phase") == "planned" and previous.get("head") == snap.head_sha
            and previous.get("base") == snap.base_sha
            and previous.get("state") == ("draft" if pull["draft"] else "ready") and not dry_run):
        _complete_transition_comment(api, assessment, previous, one_review=one_review)
    approval_allowlist: frozenset[str] | None = None
    if isinstance(trusted.config, Mapping):
        workflow_approval = trusted.config.get("workflow_approval")
        if isinstance(workflow_approval, Mapping) and workflow_approval.get("enabled") is True:
            workflows = workflow_approval.get("workflows")
            if isinstance(workflows, list):
                approval_allowlist = frozenset(workflows)
    reasons, latest = ci_state(
        api, assessment, config, pull, approval_allowlist=approval_allowlist
    )
    if _has_merge_conflicts(api, pull):
        reasons.insert(0, "Merge conflicts")
    _note_review(reasons, assessment)
    if hold_state == "active" or (
        pull["draft"] and hold_state in {"unavailable", "pending"}
    ):
        if hold_reason and hold_reason not in reasons:
            reasons.insert(0, hold_reason)
    # A person's draft hold keeps the pull in draft. A Ready transition that
    # would undo it is reported, never performed. An unreadable hold stays in
    # draft too. A pending state is ambiguous, so it stays in draft without
    # rewriting the comment on every run.
    if pull["draft"] and draft_held:
        if not dry_run and hold_state != "pending":
            guard_drafted = _guard_drafted(
                previous, head=snap.head_sha, base=snap.base_sha
            )
            held_record = {
                "repo": assessment.repo,
                "pr": assessment.pr,
                "head": snap.head_sha,
                "base": snap.base_sha,
                "state": "draft",
                "reasons": reasons,
                "phase": "held",
                "hold_reason": hold_reason,
                "guard_drafted": guard_drafted,
            }
            if hold_state == "active":
                en = (
                    f"{draft_hold.login} set this pull request to draft; it stays "
                    "in draft until a person marks it ready or a new review record "
                    "for this head is posted."
                )
                de = (
                    f"{draft_hold.login} hat diesen Pull Request auf Entwurf gesetzt; "
                    "er bleibt im Entwurf, bis eine Person ihn auf bereit setzt oder "
                    "ein neuer Review-Nachweis für diesen Head gepostet wird."
                )
            else:
                en = (
                    "The guard cannot read who set this pull request to draft; "
                    "it stays in draft."
                )
                de = (
                    "Der Guard kann nicht lesen, wer diesen Pull Request auf Entwurf "
                    "gesetzt hat; er bleibt im Entwurf."
                )
            if (
                previous.get("phase") != "held"
                or previous.get("state") != "draft"
                or previous.get("head") != snap.head_sha
                or previous.get("base") != snap.base_sha
                or previous.get("hold_reason") != hold_reason
                or previous.get("guard_drafted") != guard_drafted
            ):
                _save_record(
                    api,
                    assessment,
                    STATE_MARKER,
                    held_record,
                    en,
                    de,
                    en_title="Draft held",
                    de_title="Entwurf bleibt",
                    existing=previous_comment,
                )
        return {"action": "unchanged", "reasons": reasons, "dry_run": dry_run}
    target = None
    we_drafted = _guard_drafted(previous, head=snap.head_sha, base=snap.base_sha)
    write_hold = getattr(assessment, "write_ready_reason", "") in {
        "author has write",
        "ready by write collaborator",
    }
    restore_write_ready = bool(
        pull["draft"] and write_hold and we_drafted
        and pull.get("mergeable") is True
        and "Merge conflicts" not in reasons
        and not _review_returns_ready_to_draft(reasons)
    )
    # Write collaborator Ready hold: do not auto-draft for red/missing CI while
    # author or the latest ready_for_review actor has write/maintain/admin.
    # Confirmed merge conflicts, a missing or invalid review completion, a
    # missing second review comment, and blocking defects always return Ready
    # to Draft, including in a hold.
    # Markdown-only and guard-docs are report waivers only — they do not hold Ready through red CI.
    if (
        not pull["draft"]
        and reasons
        and write_hold
        and "Merge conflicts" not in reasons
        and not _review_returns_ready_to_draft(reasons)
    ):
        hold = {
            "repo": assessment.repo,
            "pr": assessment.pr,
            "head": snap.head_sha,
            "base": snap.base_sha,
            "state": "ready",
            "reasons": reasons,
            "phase": "applied",
        }
        if not dry_run and (
            previous.get("phase") != "applied"
            or previous.get("state") != "ready"
            or previous.get("head") != snap.head_sha
            or previous.get("base") != snap.base_sha
        ):
            _save_record(
                api,
                assessment,
                STATE_MARKER,
                hold,
                "A write collaborator holds Ready; this pull request stays ready for review.",
                "Ein Write-Collaborator hält Ready; dieser Pull Request bleibt bereit zum Review.",
                en_title="Ready held",
                de_title="Ready bleibt",
            )
        return {"action": "unchanged", "reasons": reasons, "dry_run": dry_run}
    if not pull["draft"] and reasons:
        target = "draft"
    elif pull["draft"] and restore_write_ready:
        # Recover from a lagged timeline or a draft that undid an explicit
        # write-collaborator Ready click, even when CI is still red.
        target = "ready"
    elif pull["draft"] and not reasons and pull.get("mergeable") is True and config["auto_ready"]:
        auth_comment, authorization = _own_record(api, assessment, AUTH_MARKER)
        identity = {"repo": assessment.repo, "pr": assessment.pr, "head": snap.head_sha, "base": snap.base_sha}
        owned = authorization.get("runs", [])
        if not isinstance(owned, list):
            owned = []
        # Ignored and otherwise absent workflows are not in `latest`. A stale
        # AUTH row for them must not block Ready after they were dropped from
        # the live inventory.
        current = [
            r for r in owned
            if isinstance(r, Mapping) and r.get("workflow") in latest
        ]
        auth_ok = (
            all(authorization.get(k) == v for k, v in identity.items()) and current
            and all(_field(latest.get(r.get("workflow")), "id") == r.get("run_id")
                    for r in current)
        )
        # No AUTH comment: GitHub already ran CI (org-member / in-repo). Held
        # fork runs still block via ci_state reasons until they complete.
        # An empty bot-owned payload is still a present AUTH row and must not
        # count as nothing-held.
        nothing_held = auth_comment is None
        if auth_ok or nothing_held:
            fresh = assess_pull(
                api, assessment.repo, assessment.pr, dry_run=True,
                event_actor=assessment.event_actor,
            )
            if (
                fresh.ok
                and fresh.status == "pass"
                and fresh.mode == "enforce"
                and fresh.review_ok
                and fresh.head_sha == snap.head_sha
                and fresh.base_sha == snap.base_sha
            ):
                target = "ready"
    result = {"action": target or "unchanged", "reasons": reasons, "dry_run": dry_run}
    if target is None or dry_run:
        return result
    # Re-read state/config and CI immediately before changing readiness.
    # The mergeable wait comes first, so the snapshot and configuration
    # below are read after it.
    final_pull = api.get_json(path)
    if target == "ready" and final_pull.get("mergeable") is None:
        final_pull = _await_mergeable(api, path, final_pull)
        if (
            final_pull.get("state") != "open"
            or _field(final_pull, "head", "sha") != snap.head_sha
            or _field(final_pull, "base", "sha") != snap.base_sha
        ):
            raise GuardError(
                "pull or configuration changed before lifecycle transition"
            )
    final_snap = fetch_pull(api, assessment.repo, assessment.pr)
    final_config = resolve_trusted_guard_config(api, final_snap)
    if (final_snap != snap or final_config.fingerprint != trusted.fingerprint
            or final_config.config_revision != trusted.config_revision
            or final_pull.get("draft") != pull["draft"]):
        raise GuardError("pull or configuration changed before lifecycle transition")
    final_reasons, _ = ci_state(
        api, assessment, config, final_pull, approval_allowlist=approval_allowlist
    )
    if _has_merge_conflicts(api, final_pull):
        final_reasons.insert(0, "Merge conflicts")
    _note_review(final_reasons, assessment)
    if hold_state == "active" or (
        target == "draft" and hold_state == "unavailable"
    ):
        if hold_reason and hold_reason not in final_reasons:
            final_reasons.insert(0, hold_reason)
    if target == "ready" and (
        "Merge conflicts" in final_reasons or final_pull.get("mergeable") is not True
    ):
        return {"action": "unchanged", "reasons": final_reasons, "dry_run": False}
    if (
        target == "ready"
        and not restore_write_ready
        and (final_reasons or final_pull.get("mergeable") is not True)
    ):
        return {"action": "unchanged", "reasons": final_reasons, "dry_run": False}
    if (
        target == "draft"
        and write_hold
        and "Merge conflicts" not in final_reasons
        and not _review_returns_ready_to_draft(final_reasons)
    ):
        hold = {
            "repo": assessment.repo,
            "pr": assessment.pr,
            "head": snap.head_sha,
            "base": snap.base_sha,
            "state": "ready",
            "reasons": final_reasons,
            "phase": "applied",
        }
        if not dry_run and (
            previous.get("phase") != "applied"
            or previous.get("state") != "ready"
            or previous.get("head") != snap.head_sha
            or previous.get("base") != snap.base_sha
        ):
            _save_record(
                api,
                assessment,
                STATE_MARKER,
                hold,
                "A write collaborator holds Ready; this pull request stays ready for review.",
                "Ein Write-Collaborator hält Ready; dieser Pull Request bleibt bereit zum Review.",
                en_title="Ready held",
                de_title="Ready bleibt",
            )
        return {"action": "unchanged", "reasons": final_reasons, "dry_run": False}
    if target == "draft" and not final_reasons:
        return {"action": "unchanged", "reasons": [], "dry_run": False}
    record = {"repo": assessment.repo, "pr": assessment.pr, "head": snap.head_sha,
              "base": snap.base_sha, "state": target, "reasons": final_reasons,
              "phase": "planned", "review_heads": _review_heads(assessment),
              "guard_drafted": we_drafted}
    planned_comment = _save_record(
        api, assessment, STATE_MARKER, record,
        "I am checking the final conditions for the documented readiness change.",
        "Ich prüfe die letzten Voraussetzungen für die dokumentierte Statusänderung.",
        en_title="Checking readiness", de_title="Status wird geprüft", create=True)
    if fetch_pull(api, assessment.repo, assessment.pr) != snap:
        raise GuardError("pull changed after lifecycle intent; no readiness change")
    if target == "ready":
        fresh = assess_pull(
            api, assessment.repo, assessment.pr, dry_run=True,
            event_actor=assessment.event_actor,
        )
        fields = ("head_sha", "base_sha", "config_revision", "config_fingerprint", "report_fingerprint", "approval_fingerprint")
        if (not fresh.ok or fresh.status != "pass" or fresh.mode != "enforce"
                or not fresh.review_ok
                or any(getattr(fresh, f) != getattr(assessment, f) for f in fields)):
            raise GuardError("A38 evidence changed before Ready transition")
        if restore_write_ready and not fresh.write_ready:
            raise GuardError("write-ready waiver changed before Ready transition")
        # The final assessment may select different review comments. The
        # Ready comment and crash recovery must name the evidence actually
        # used, so persist the planned record again only when it changed.
        final_heads = _review_heads(fresh)
        if record.get("review_heads") != final_heads:
            record["review_heads"] = final_heads
            _save_record(
                api, assessment, STATE_MARKER, record,
                "I am checking the final conditions for the documented readiness change.",
                "Ich prüfe die letzten Voraussetzungen für die dokumentierte Statusänderung.",
                en_title="Checking readiness", de_title="Status wird geprüft",
                existing=planned_comment,
            )
        # Re-check the human hold immediately before Ready. A hold that
        # appeared after the first read blocks the mutation; the guard does
        # not mark Ready over a person's draft.
        fresh_first_head = getattr(fresh, "review_first_head", "") or ""
        fresh_first_created_at = getattr(fresh, "review_first_created_at", "") or ""
        final_hold_status, final_hold = load_draft_hold(
            api, assessment.repo, assessment.pr, guard_user_id=guard_user_id
        )
        final_hold_state, final_hold_reason = _draft_hold_state(
            final_hold_status,
            final_hold,
            current_head=snap.head_sha,
            first_head=(
                fresh_first_head
                if isinstance(fresh_first_head, str) and fresh_first_head
                else first_head
            ),
            first_created_at=(
                fresh_first_created_at
                if isinstance(fresh_first_created_at, str)
                and fresh_first_created_at
                else first_created_at
            ),
        )
        if final_hold_state in {"active", "unavailable", "pending"}:
            blocked = list(final_reasons)
            if final_hold_reason and final_hold_reason not in blocked:
                blocked.insert(0, final_hold_reason)
            return {"action": "unchanged", "reasons": blocked, "dry_run": False}
    try:
        changed = _transition(api, pull["node_id"], target == "draft")
    except LifecycleDraftUnchanged:
        record["phase"] = "applied"
        record["state"] = "ready"
        _save_record(
            api,
            assessment,
            STATE_MARKER,
            record,
            "Readiness is unchanged; convert to Draft did not take effect.",
            "Der Status bleibt unverändert; die Umstellung auf Draft hat nicht gegriffen.",
            en_title="Readiness unchanged",
            de_title="Status unverändert",
        )
        return {"action": "unchanged", "reasons": final_reasons, "dry_run": False}
    assessment.writes.append(f"pull:{target}")
    if target == "ready" and (changed.get("headRefOid") != snap.head_sha or changed.get("baseRefOid") != snap.base_sha):
        try:
            _transition(api, pull["node_id"], True)
        except LifecycleDraftUnchanged as exc:
            raise GuardError("pull changed during Ready transition; Draft restore did not take effect") from exc
        raise GuardError("pull changed during Ready transition; restored Draft")
    confirmed = api.get_json(path)
    want_draft = target == "draft"
    observed = confirmed.get("draft")
    if type(observed) is not bool or observed != want_draft:
        raise GuardError(
            f"PR lifecycle REST draft did not match intended Ready/Draft state (observed {observed!r})"
        )
    _complete_transition_comment(api, assessment, record, one_review=one_review)
    result["reasons"] = final_reasons
    return result
