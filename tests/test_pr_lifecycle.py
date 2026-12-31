"""CI completion, ownership, conflicts and transitions through the real guard."""
import copy
import json
from urllib.parse import urlparse

import pytest

from agent_cli import pr_lifecycle
from agent_cli.a38_guard import (
    GuardError,
    assess_pull,
    reconcile_pull,
    status_context_enforce,
)
from agent_cli.a38_review import (
    BLOCKING_REVIEW_REASON,
    LIFECYCLE_REASON,
    SECOND_REVIEW_MISSING,
)
from agent_cli.pr_guard_config import load_pr_guard_config, PrGuardConfigError
from agent_cli.pr_lifecycle import (
    AUTH_MARKER,
    MANUAL_MARKER,
    STATE_MARKER,
    visible_transition_sentences,
    visible_transition_titles,
)
from test_a38_guard import AUTHOR_ID, HEAD, BASE, BASE2, BOT_ID, REPO, _report_comment
from test_a38_review import _body, _v2_second
from test_workflow_approval_core import ApprovalAPI, PATH

pytestmark = pytest.mark.no_pg
GUARD = ".github/workflows/guard.yml"


def test_visible_transition_sentences_action_required_only():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [f"CI not green: {PATH} (action_required)"],
    })
    assert en == (
        "This pull request is back in Draft because CI is waiting for approval."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil die CI auf Freigabe wartet."
    )
    assert " or " not in en
    assert " oder " not in de
    assert "merge conflicts" not in en.lower()
    assert "Merge-Konflikte" not in de


def test_visible_transition_sentences_merge_conflicts_only():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": ["Merge conflicts"],
    })
    assert en == (
        "This pull request is back in Draft because merge conflicts exist."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil Merge-Konflikte bestehen."
    )
    assert " or " not in en
    assert " oder " not in de
    assert "CI" not in en
    assert "CI" not in de


def test_visible_transition_sentences_conflicts_and_ci_failed():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [
            "Merge conflicts",
            f"CI not green: {PATH} (failure)",
        ],
    })
    assert en == (
        "This pull request is back in Draft because merge conflicts exist and CI failed."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil Merge-Konflikte bestehen "
        "und die CI fehlgeschlagen ist."
    )
    assert " or " not in en
    assert " oder " not in de


def test_visible_transition_sentences_product_pull_request_shape():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [
            "CI not green: .github/workflows/api-pr.yaml (action_required)",
            "CI not green: .github/workflows/codeql.yml (action_required)",
            "Required CI check not green: .github/workflows/api-pr.yaml / Test",
            "CI status not green: A38 / report (develop) (failure)",
        ],
    })
    assert en == (
        "This pull request is back in Draft because CI is waiting for approval "
        "and A38 is not green."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil die CI auf Freigabe wartet "
        "und A38 nicht grün ist."
    )
    assert " or " not in en
    assert " oder " not in de
    assert "merge conflicts" not in en.lower()


def test_visible_transition_sentences_mixed_non_a38_failure_and_a38():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [
            "CI not green: .github/workflows/api-pr.yaml (failure)",
            "CI status not green: A38 / report (develop) (failure)",
        ],
    })
    assert en == (
        "This pull request is back in Draft because CI failed and A38 is not green."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil die CI fehlgeschlagen ist "
        "und A38 nicht grün ist."
    )
    assert " or " not in en
    assert " oder " not in de
    assert "merge conflicts" not in en.lower()
    assert "Merge-Konflikte" not in de


def test_visible_transition_sentences_cancelled_only():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [f"CI not green: {PATH} (cancelled)"],
    })
    assert en == (
        "This pull request is back in Draft because CI was cancelled."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil die CI abgebrochen wurde."
    )
    assert " or " not in en
    assert " oder " not in de
    assert "failed" not in en
    assert "merge conflicts" not in en.lower()
    assert "Merge-Konflikte" not in de


def test_visible_transition_sentences_false_positive_a38_name():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": ["CI not green: .github/workflows/A38-compat.yml (failure)"],
    })
    assert en == (
        "This pull request is back in Draft because CI failed."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil die CI fehlgeschlagen ist."
    )
    assert "A38 is not green" not in en
    assert "A38 nicht grün" not in de
    assert " or " not in en
    assert " oder " not in de
    assert "merge conflicts" not in en.lower()
    assert "Merge-Konflikte" not in de


def test_visible_transition_sentences_restore_author_write_action_required():
    en, de = visible_transition_sentences(
        {
            "state": "ready",
            "reasons": [f"CI not green: {PATH} (action_required)"],
        },
        write_ready_reason="author has write",
    )
    assert en == (
        "The author has write; this pull request is ready for review "
        "even though CI is waiting for approval."
    )
    assert de == (
        "Der Autor hat Write; dieser Pull Request ist bereit zum Review, "
        "auch wenn die CI auf Freigabe wartet."
    )
    assert " or " not in en
    assert " oder " not in de
    assert "or merge conflicts" not in en
    assert "Merge-Konflikte" not in de


def test_visible_transition_sentences_green_ready_unchanged():
    en, de = visible_transition_sentences({"state": "ready", "reasons": []})
    assert en == (
        "Required CI is green, the review completion is present, "
        "and no merge conflicts exist; this pull request is ready for review. "
        "Two review comments are required. "
        "One review is enough only when the pull request opener is listed in "
        "one_review_authors in the trusted .github/pr-guard.json on the default branch. "
        "A missing file, a missing key, or an empty list keeps two reviews required. "
        "An entry that exists only on the pull request head does not count."
    )
    assert de == (
        "Die Required CI ist grün, der Review-Abschluss liegt vor "
        "und es gibt keine Merge-Konflikte; dieser Pull Request ist bereit "
        "zum Review. Zwei Review-Kommentare sind Pflicht. "
        "Ein Review reicht nur, wenn der PR-Eröffner in one_review_authors der "
        "vertrauenswürdigen .github/pr-guard.json auf dem Default-Branch steht. "
        "Fehlt die Datei, der Schlüssel, oder ist die Liste leer, bleiben zwei Reviews Pflicht. "
        "Ein Eintrag nur im PR-Head zählt nicht."
    )


def test_visible_transition_sentences_green_ready_names_the_one_review_exception():
    en, de = visible_transition_sentences(
        {"state": "ready", "reasons": []}, one_review=True
    )
    assert "because this pull request opener is listed in one_review_authors." in en
    assert "One review is enough only when the pull request opener is listed in one_review_authors" in en
    assert "An entry that exists only on the pull request head does not count." in en
    assert "weil dieser PR-Eröffner in one_review_authors steht." in de
    assert "Ein Review reicht nur, wenn der PR-Eröffner in one_review_authors" in de
    assert "Ein Eintrag nur im PR-Head zählt nicht." in de
    assert "Two review comments are required." not in en


def test_visible_transition_sentences_draft_names_the_stale_record_head():
    record_head = "b" * 12
    current_head = "a" * 12
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [
            f"review head {record_head} is not the current head {current_head}"
        ],
    })
    assert (
        f"The review record names `{record_head}`, but the current head "
        f"`{current_head}` changes more than markdown files after it."
    ) in en
    assert (
        f"Der Review-Nachweis nennt `{record_head}`, aber der aktuelle Head "
        f"`{current_head}` ändert danach mehr als Markdown-Dateien."
    ) in de


def test_visible_transition_sentences_draft_names_the_wrong_record_head():
    record_head = "b" * 12
    current_head = "a" * 12
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [
            "review head does not match the pull request "
            f"(review head {record_head}, current head {current_head})"
        ],
    })
    assert (
        f"The review record names `{record_head}`, which is not a commit of this "
        f"pull request at the current head `{current_head}`; post a new review "
        "for the current head."
    ) in en
    assert (
        f"Der Review-Nachweis nennt `{record_head}`, das ist kein Commit dieses "
        f"Pull Requests am aktuellen Head `{current_head}`; für den aktuellen "
        "Head einen neuen Review posten."
    ) in de


def test_visible_transition_sentences_names_one_sentence_per_wrong_record_head():
    record_head = "b" * 12
    first_reason = (
        "review head does not match the pull request "
        f"(review head {record_head}, current head {'a' * 12})"
    )
    second_reason = (
        "review head does not match the pull request "
        f"(review head {record_head}, current head {'c' * 12})"
    )
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [first_reason, second_reason],
    })
    assert en.count(f"The review record names `{record_head}`") == 1
    assert de.count(f"Der Review-Nachweis nennt `{record_head}`") == 1


def test_visible_transition_sentences_ready_names_a_markdown_only_ancestor():
    ancestor = "b" * 40
    current = "a" * 40
    en, de = visible_transition_sentences({
        "state": "ready",
        "head": current,
        "reasons": [],
        "review_heads": [ancestor],
    })
    assert "changes only markdown files after it" in en
    assert "ändert danach nur Markdown-Dateien" in de


def test_visible_transition_sentences_queued_ci():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [f"CI not green: {PATH} (queued)"],
    })
    assert en == (
        "This pull request is back in Draft because CI is still running."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil die CI noch läuft."
    )
    assert " or " not in en
    assert " oder " not in de


def test_visible_transition_titles_back_to_draft():
    en, de = visible_transition_titles({
        "state": "draft",
        "reasons": ["Merge conflicts"],
    })
    assert en == "Back to draft"
    assert de == "Zurück auf Entwurf"
    assert "CI" not in en
    assert " or " not in en


def test_visible_transition_titles_ready_despite_blockers():
    en, de = visible_transition_titles({
        "state": "ready",
        "reasons": [f"CI not green: {PATH} (action_required)"],
    })
    assert en == "Ready despite blockers"
    assert de == "Bereit trotz Hindernissen"


def test_visible_transition_titles_ready_for_review():
    en, de = visible_transition_titles({"state": "ready", "reasons": []})
    assert en == "Ready for review"
    assert de == "Bereit zum Review"


def test_visible_transition_sentences_missing_required_ci():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [f"Missing required CI: {PATH}"],
    })
    assert en == (
        "This pull request is back in Draft because required CI is missing."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil erforderliche CI fehlt."
    )
    assert " or " not in en
    assert " oder " not in de


class LifecycleAPI(ApprovalAPI):
    def __init__(self):
        super().__init__()
        self.config["lifecycle"] = {"enabled": True, "auto_ready": True,
                                  "required_workflows": [PATH], "ignored_workflows": [GUARD]}
        self.set_pr_guard_config(self.config)
        self.pull.update(draft=False, mergeable=True, node_id="PR_example")
        self.runs[0].update(check_suite_id=201, conclusion="success")
        self.checks = []
        self.checks_by_sha = {}
        self.transitions = []
        self.graphql_error = False
        self.graphql_noop_draft = False
        self.graphql_ready_without_rest = False
        self.graphql_noop_ready = False
        self.graphql_noop_ready_null = False
        self.graphql_mergeable = "MERGEABLE"
        self.mutate_during_transition = False
        self.fail_comment_once = False

    def request_fn(self, method, url, body=None):
        path = urlparse(url).path
        if method == "GET" and path.endswith("/check-runs"):
            sha = path.split("/commits/")[1].split("/")[0]
            if sha in self.checks_by_sha:
                checks = self.checks_by_sha[sha]
            elif sha == self.pull["head"]["sha"]:
                checks = self.checks
            else:
                checks = []
            return 200, {"total_count": len(checks), "check_runs": copy.deepcopy(checks)}, {}
        if method == "POST" and path == "/graphql":
            payload = json.loads(body)
            if "reviewThreads" in payload.get("query", ""):
                return super().request_fn(method, url, body)
            assert payload["variables"] == {"id": "PR_example"}
            assert "mergePullRequest" not in payload["query"]
            query = payload["query"]
            if (
                "mergeable" in query
                and "convertPullRequestToDraft" not in query
                and "markPullRequestReadyForReview" not in query
            ):
                return 200, {"data": {"node": {"mergeable": self.graphql_mergeable}}}, {}
            operation = "convertPullRequestToDraft" if "convertPullRequestToDraft" in query else "markPullRequestReadyForReview"
            if self.graphql_error:
                return 200, {"errors": [{"message": "denied"}]}, {}
            if self.graphql_noop_draft and operation == "convertPullRequestToDraft":
                return 200, {"data": {operation: {"pullRequest": {
                    "id": "PR_example", "isDraft": False,
                    "headRefOid": self.pull["head"]["sha"], "baseRefOid": BASE}}}}, {}
            if self.graphql_ready_without_rest and operation == "markPullRequestReadyForReview":
                return 200, {"data": {operation: {"pullRequest": {
                    "id": "PR_example", "isDraft": False,
                    "headRefOid": self.pull["head"]["sha"], "baseRefOid": BASE}}}}, {}
            if self.graphql_noop_ready and operation == "markPullRequestReadyForReview":
                return 200, {"data": {operation: {"pullRequest": {
                    "id": "PR_example", "isDraft": True,
                    "headRefOid": self.pull["head"]["sha"], "baseRefOid": BASE}}}}, {}
            if self.graphql_noop_ready_null and operation == "markPullRequestReadyForReview":
                return 200, {"data": {operation: {"pullRequest": {
                    "id": "PR_example", "isDraft": None,
                    "headRefOid": self.pull["head"]["sha"], "baseRefOid": BASE}}}}, {}
            self.pull["draft"] = operation == "convertPullRequestToDraft"
            self.transitions.append(self.pull["draft"])
            if self.mutate_during_transition:
                self.pull["head"]["sha"] = BASE2
            return 200, {"data": {operation: {"pullRequest": {
                "id": "PR_example", "isDraft": self.pull["draft"],
                "headRefOid": self.pull["head"]["sha"], "baseRefOid": BASE}}}}, {}
        if method == "PATCH" and "/issues/comments/" in path and self.fail_comment_once:
            payload = json.loads(body)
            if STATE_MARKER in payload.get("body", "") and '"phase": "applied"' in payload["body"]:
                self.fail_comment_once = False
                return 503, {}, {}
        return super().request_fn(method, url, body)

    def own_authorization(self, **changes):
        record = {"repo": REPO, "pr": 1, "head": HEAD, "base": BASE,
                  "runs": [{"run_id": 101, "workflow": PATH}]}
        record.update(changes)
        self.comments.append({
            "id": 500,
            "user": {"id": BOT_ID},
            "created_at": "2026-09-05T12:00:00Z",
            "body": AUTH_MARKER + "\n```json\n" + json.dumps(record) + "\n```",
        })


@pytest.mark.parametrize("status,conclusion", [
    ("queued", None), ("waiting", None), ("in_progress", None), ("pending", None),
    ("completed", "failure"), ("completed", "cancelled"), ("completed", "timed_out"),
    ("completed", "action_required"), ("completed", "skipped"), ("completed", "neutral"),
])
def test_not_fully_green_returns_ready_to_draft_once(status, conclusion):
    fake = LifecycleAPI()
    fake.runs[0].update(status=status, conclusion=conclusion)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.pull["draft"] and fake.transitions == [True]
    comments = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert len(comments) == 1 and '"phase": "applied"' in comments[0]["body"]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]
    assert len([c for c in fake.comments if c["body"].startswith(STATE_MARKER)]) == 1


def test_draft_comment_names_action_required_without_or_merge_conflicts():
    fake = LifecycleAPI()
    fake.pull["head"]["repo"]["full_name"] = REPO
    fake.runs[0].update(status="completed", conclusion="action_required")
    reconcile_pull(fake.api(), REPO, 1)
    comments = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert len(comments) == 1
    body = comments[0]["body"]
    assert '"phase": "applied"' in body
    assert "CI is waiting for approval" in body
    assert "die CI auf Freigabe wartet" in body
    assert "or merge conflicts" not in body
    assert "oder Merge-Konflikte" not in body


def test_draft_comment_names_merge_conflicts_only():
    fake = LifecycleAPI()
    fake.pull["mergeable"] = False
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.pull["draft"] and fake.transitions == [True]
    comments = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert len(comments) == 1
    body = comments[0]["body"]
    assert "This pull request is back in Draft because merge conflicts exist." in body
    assert "Dieser Pull Request steht wieder auf Draft, weil Merge-Konflikte bestehen." in body
    en = body.split("EN:\n", 1)[1].split("\n\nDE:\n", 1)[0]
    de = body.split("DE:\n", 1)[1].split("\n\n<details>", 1)[0]
    assert en == (
        "Back to draft\n"
        "This pull request is back in Draft because merge conflicts exist."
    )
    assert de == (
        "Zurück auf Entwurf\n"
        "Dieser Pull Request steht wieder auf Draft, weil Merge-Konflikte bestehen."
    )
    assert "CI" not in en and " or " not in en
    assert "CI" not in de and " oder " not in de


def test_draft_comment_joins_conflicts_and_failed_ci_with_and():
    fake = LifecycleAPI()
    fake.pull["mergeable"] = False
    fake.runs[0].update(status="completed", conclusion="failure")
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.pull["draft"] and fake.transitions == [True]
    comments = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert len(comments) == 1
    body = comments[0]["body"]
    assert (
        "This pull request is back in Draft because merge conflicts exist and CI failed."
        in body
    )
    assert (
        "Dieser Pull Request steht wieder auf Draft, weil Merge-Konflikte bestehen "
        "und die CI fehlgeschlagen ist."
    ) in body
    en = body.split("EN:\n", 1)[1].split("\n\nDE:\n", 1)[0]
    de = body.split("DE:\n", 1)[1].split("\n\n<details>", 1)[0]
    assert en == (
        "Back to draft\n"
        "This pull request is back in Draft because merge conflicts exist and CI failed."
    )
    assert de == (
        "Zurück auf Entwurf\n"
        "Dieser Pull Request steht wieder auf Draft, weil Merge-Konflikte bestehen "
        "und die CI fehlgeschlagen ist."
    )
    assert " or " not in en
    assert " oder " not in de


def test_draft_comment_names_a38_when_author_report_missing():
    fake = LifecycleAPI()
    fake.comments.clear()
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.pull["draft"] and fake.transitions == [True]
    comments = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert len(comments) == 1
    body = comments[0]["body"]
    assert "This pull request is back in Draft because A38 is not green." in body
    assert "Dieser Pull Request steht wieder auf Draft, weil A38 nicht grün ist." in body
    assert "or merge conflicts" not in body
    assert "oder Merge-Konflikte" not in body


def test_missing_ci_is_not_vacuously_green():
    fake = LifecycleAPI()
    fake.runs.clear()
    result = reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]
    assert result.lifecycle["reasons"] == [f"Missing required CI: {PATH}"]


def test_excluded_scope_skips_lifecycle_even_with_conflicts():
    fake = LifecycleAPI()
    fake.pull["mergeable"] = False
    fake.config["a38"]["default"] = "exclude"
    fake.set_pr_guard_config(fake.config)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.status == "not_applicable"
    assert result.scope_decision == "exclude"
    assert fake.transitions == []
    assert result.lifecycle == {}
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]


def test_excluded_target_with_in_progress_required_ci_skips_lifecycle():
    fake = LifecycleAPI()
    fake.runs[0].update(status="in_progress", conclusion=None)
    fake.config["a38"]["default"] = "exclude"
    fake.set_pr_guard_config(fake.config)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.status == "not_applicable"
    assert result.scope_decision == "exclude"
    assert fake.transitions == []
    assert result.lifecycle == {}
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]


def test_main_target_without_config_skips_lifecycle_even_with_red_ci():
    fake = LifecycleAPI()
    fake.pull["base"]["ref"] = "main"
    fake.set_pr_guard_config(None)
    fake.runs[0].update(status="in_progress", conclusion=None)
    fake.pull["mergeable"] = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.status == "not_applicable"
    assert result.scope_decision == "exclude"
    assert fake.transitions == []
    assert result.lifecycle == {}
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert fake.pull["draft"] is False


def test_main_target_with_enforce_list_and_lifecycle_skips_red_ci():
    fake = LifecycleAPI()
    fake.pull["base"]["ref"] = "main"
    fake.config["a38"]["enforce"] = ["main"]
    fake.set_pr_guard_config(fake.config)
    fake.runs[0].update(status="in_progress", conclusion=None)
    fake.pull["mergeable"] = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.status == "not_applicable"
    assert result.scope_decision == "exclude"
    assert fake.transitions == []
    assert result.lifecycle == {}
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert fake.pull["draft"] is False


def test_unknown_mergeability_never_promotes_or_invents_conflicts():
    fake = LifecycleAPI()
    fake.pull["mergeable"] = None
    fake.own_authorization()
    reconcile_pull(fake.api(), REPO, 1)
    fake.pull["draft"] = True
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []


def test_draft_waits_for_mergeable_then_marks_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["mergeable"] = None
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    original_get_json = api.get_json
    pull_reads = 0
    delays: list[float] = []

    def get_json(path: str):
        nonlocal pull_reads
        data = original_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            pull_reads += 1
            data = dict(data)
            data["mergeable"] = True if pull_reads >= 3 else None
        return data

    api.get_json = get_json
    api._sleep = delays.append
    result = pr_lifecycle.reconcile_lifecycle(api, assessment)
    assert result["action"] == "ready"
    assert fake.transitions == [False]
    assert delays == [2.0]


def test_draft_mergeable_wait_rejects_changed_head():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["mergeable"] = None
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    original_get_json = api.get_json
    pull_reads = 0
    delays: list[float] = []

    def get_json(path: str):
        nonlocal pull_reads
        data = original_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            pull_reads += 1
            if pull_reads >= 3:
                data["mergeable"] = True
                data["head"]["sha"] = BASE2
        return data

    api.get_json = get_json
    api._sleep = delays.append
    with pytest.raises(GuardError, match="changed before lifecycle assessment"):
        pr_lifecycle.reconcile_lifecycle(api, assessment)
    assert fake.transitions == []
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert not [w for w in fake.writes if w.startswith("comment:")]
    assert delays == [2.0]


def test_draft_mergeable_wait_closed_pull_is_read_only():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["mergeable"] = None
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    original_get_json = api.get_json
    pull_reads = 0
    delays: list[float] = []

    def get_json(path: str):
        nonlocal pull_reads
        data = original_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            pull_reads += 1
            if pull_reads >= 3:
                data["state"] = "closed"
        return data

    api.get_json = get_json
    api._sleep = delays.append
    assert pr_lifecycle.reconcile_lifecycle(api, assessment) == {}
    assert fake.transitions == []
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert not [w for w in fake.writes if w.startswith("comment:")]
    assert delays == [2.0]


def test_final_mergeable_wait_rejects_changed_head(monkeypatch):
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["mergeable"] = True
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    delays: list[float] = []

    def fresh_assessment(*args, **kwargs):
        result = assess_pull(*args, **kwargs)
        fake.pull["mergeable"] = None
        return result

    def change_head_during_wait(delay: float) -> None:
        delays.append(delay)
        fake.pull["head"]["sha"] = BASE2
        fake.pull["mergeable"] = True

    monkeypatch.setattr("agent_cli.a38_guard.assess_pull", fresh_assessment)
    api._sleep = change_head_during_wait
    with pytest.raises(GuardError, match="changed before lifecycle transition"):
        pr_lifecycle.reconcile_lifecycle(api, assessment)
    assert fake.transitions == []
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert not [w for w in fake.writes if w.startswith("comment:")]
    assert delays == [2.0]


def test_final_mergeable_wait_rejects_changed_config(monkeypatch):
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["mergeable"] = True
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    delays: list[float] = []

    def fresh_assessment(*args, **kwargs):
        result = assess_pull(*args, **kwargs)
        fake.pull["mergeable"] = None
        return result

    def change_config_during_wait(delay: float) -> None:
        delays.append(delay)
        fake.set_pr_guard_config(fake.config, revision=BASE2)
        fake.ref_commits["develop"] = BASE2
        fake.pull["mergeable"] = True

    monkeypatch.setattr("agent_cli.a38_guard.assess_pull", fresh_assessment)
    api._sleep = change_config_during_wait
    with pytest.raises(GuardError, match="changed before lifecycle transition"):
        pr_lifecycle.reconcile_lifecycle(api, assessment)
    assert fake.transitions == []
    assert not [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert not [w for w in fake.writes if w.startswith("comment:")]
    assert delays == [2.0]


def test_draft_still_unknown_after_mergeable_retries_stays_unchanged():
    baseline_fake = LifecycleAPI()
    baseline_fake.pull["draft"] = True
    baseline_fake.pull["mergeable"] = True
    baseline_fake.runs[0].update(status="in_progress", conclusion=None)
    baseline_api = baseline_fake.api()
    baseline_assessment = assess_pull(baseline_api, REPO, 1)
    baseline_get_json = baseline_api.get_json
    baseline_pull_reads = 0

    def baseline_counting_get_json(path: str):
        nonlocal baseline_pull_reads
        data = baseline_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            baseline_pull_reads += 1
        return data

    baseline_api.get_json = baseline_counting_get_json
    baseline_result = pr_lifecycle.reconcile_lifecycle(
        baseline_api, baseline_assessment
    )
    assert baseline_result["action"] == "unchanged"
    assert baseline_fake.transitions == []

    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["mergeable"] = None
    fake.runs[0].update(status="in_progress", conclusion=None)
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    original_get_json = api.get_json
    pull_reads = 0
    delays: list[float] = []

    def get_json(path: str):
        nonlocal pull_reads
        data = original_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            pull_reads += 1
            data = dict(data)
            data["mergeable"] = None
        return data

    api.get_json = get_json
    api._sleep = delays.append
    result = pr_lifecycle.reconcile_lifecycle(api, assessment)
    assert result["action"] == "unchanged"
    assert fake.transitions == []
    assert pull_reads == baseline_pull_reads + 3
    assert delays == [2.0, 4.0, 6.0]


def test_ready_pull_with_unknown_mergeable_does_not_wait():
    baseline_fake = LifecycleAPI()
    baseline_fake.pull["draft"] = False
    baseline_fake.pull["mergeable"] = True
    baseline_api = baseline_fake.api()
    baseline_assessment = assess_pull(baseline_api, REPO, 1)
    baseline_get_json = baseline_api.get_json
    baseline_pull_reads = 0

    def baseline_counting_get_json(path: str):
        nonlocal baseline_pull_reads
        data = baseline_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            baseline_pull_reads += 1
        return data

    baseline_api.get_json = baseline_counting_get_json
    pr_lifecycle.reconcile_lifecycle(baseline_api, baseline_assessment)

    fake = LifecycleAPI()
    fake.pull["draft"] = False
    fake.pull["mergeable"] = None
    api = fake.api()
    assessment = assess_pull(api, REPO, 1)
    original_get_json = api.get_json
    pull_reads = 0
    delays: list[float] = []

    def get_json(path: str):
        nonlocal pull_reads
        data = original_get_json(path)
        if path == f"/repos/{REPO}/pulls/1":
            pull_reads += 1
            data = dict(data)
            data["mergeable"] = None
        return data

    api.get_json = get_json
    api._sleep = delays.append
    result = pr_lifecycle.reconcile_lifecycle(api, assessment)
    assert result["action"] == "unchanged"
    assert pull_reads == baseline_pull_reads
    assert delays == []


def test_approval_then_pending_then_green_promotes_once_without_rerunning():
    fake = LifecycleAPI()
    fake.runs[0]["conclusion"] = "action_required"
    first = reconcile_pull(fake.api(), REPO, 1)
    assert first.workflow_approvals[0]["status"] == "approved"
    assert fake.posts == [101] and fake.transitions == [True]
    assert len([c for c in fake.comments if c["body"].startswith(AUTH_MARKER)]) == 1
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]
    fake.runs[0].update(status="completed", conclusion="success")
    assert reconcile_pull(fake.api(), REPO, 1).lifecycle["action"] == "ready"
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.posts == [101] and fake.transitions == [True, False]


def test_older_hold_records_newer_success_and_auto_readies_once():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.runs[0].update(conclusion="action_required", created_at="2026-09-05T11:00:00Z")
    fake.runs.append(fake.run(
        id=102,
        created_at="2026-09-05T11:01:00Z",
        status="completed",
        conclusion="success",
        check_suite_id=202,
    ))
    first = reconcile_pull(fake.api(), REPO, 1)
    assert fake.posts == [101]
    assert first.lifecycle["action"] == "ready"
    assert fake.transitions == [False]
    auths = [c for c in fake.comments if c["body"].startswith(AUTH_MARKER)]
    assert len(auths) == 1
    runs = json.loads(auths[0]["body"].split("```json\n", 1)[1].split("\n```", 1)[0])["runs"]
    assert any(row.get("run_id") == 102 for row in runs)
    assert not any(row.get("run_id") == 101 for row in runs)
    assert first.ci_results[0]["status"] == "posted"
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.posts == [101]
    assert fake.transitions == [False]


def test_multiple_auth_comments_use_latest_and_do_not_raise_ambiguous():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    identity = {"repo": REPO, "pr": 1, "head": HEAD, "base": BASE}
    fake.comments.append({
        "id": 500,
        "user": {"id": BOT_ID},
        "body": AUTH_MARKER + "\n```json\n" + json.dumps({
            **identity, "runs": [{"run_id": 999, "workflow": PATH}],
        }) + "\n```",
    })
    fake.comments.append({
        "id": 501,
        "user": {"id": BOT_ID},
        "body": AUTH_MARKER + "\n```json\n" + json.dumps({
            **identity, "runs": [{"run_id": 101, "workflow": PATH}],
        }) + "\n```",
    })
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "ready"
    assert fake.transitions == [False]


def test_green_without_auth_auto_ready_when_nothing_was_held():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]
    bodies = [c["body"] for c in fake.comments if "PR-GUARD:LIFECYCLE:v1" in c["body"]]
    assert bodies
    assert "Required CI is green" in bodies[-1]
    assert "authorized CI runs" not in bodies[-1]


def test_empty_bot_owned_auth_payload_does_not_count_as_nothing_held():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.comments.append({
        "id": 500,
        "user": {"id": BOT_ID},
        "body": AUTH_MARKER + "\n```json\n{}\n```",
    })
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []


def test_non_bot_auth_comment_is_ignored_like_missing_row():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization(head=BASE2, runs=[{"run_id": 999, "workflow": PATH}])
    fake.comments[-1]["user"]["id"] = 77
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


@pytest.mark.parametrize("case", ["head", "base", "run", "report", "disabled"])
def test_green_alone_does_not_authorize_auto_ready(case):
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    if case in {"head", "base"}:
        fake.comments[-1]["body"] = fake.comments[-1]["body"].replace(HEAD if case == "head" else BASE, BASE2)
    elif case == "run":
        fake.runs[0]["id"] = 102
    elif case == "report":
        fake.comments = fake.comments[1:]
    elif case == "disabled":
        fake.config["lifecycle"]["auto_ready"] = False
        fake.set_pr_guard_config(fake.config)
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []


def test_ignored_workflow_left_in_auth_does_not_block_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization(runs=[
        {"run_id": 101, "workflow": PATH},
        {"run_id": 999, "workflow": GUARD},
    ])
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_auth_only_ignored_workflow_does_not_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization(runs=[{"run_id": 999, "workflow": GUARD}])
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []


def test_guard_itself_and_superseded_failures_do_not_block():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.runs.append(fake.run(id=99, check_suite_id=199, conclusion="failure", created_at="2026-09-04T00:00:00Z"))
    fake.runs.append(fake.run(id=102, path=GUARD, check_suite_id=202, event="pull_request_target", status="in_progress", conclusion=None))
    fake.checks = [dict(id=10, name="old test", check_suite={"id": 199}, status="completed", conclusion="failure"),
                   dict(id=11, name="guard", check_suite={"id": 202}, status="in_progress", conclusion=None)]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_synthetic_build_failed_startup_failure_does_not_block():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.runs.append(fake.run(id=103, path="BuildFailed", check_suite_id=203, conclusion="startup_failure"))
    fake.checks = [dict(id=12, name="startup", check_suite={"id": 203}, status="completed", conclusion="failure")]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_build_failed_other_conclusion_is_not_ignored():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.runs.append(fake.run(id=104, path="BuildFailed", check_suite_id=204, conclusion="failure"))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.transitions == []
    assert "CI not green: BuildFailed (failure)" in result.lifecycle["reasons"]


def test_startup_failure_on_real_path_is_not_ignored():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.runs.append(fake.run(id=90, check_suite_id=205, conclusion="startup_failure", created_at="2026-09-05T12:00:00Z"))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.transitions == []
    assert f"CI not green: {PATH} (startup_failure)" in result.lifecycle["reasons"]


@pytest.mark.parametrize("status,conclusion", [("in_progress", None), ("completed", "failure")])
def test_independent_check_blocks_ready(status, conclusion):
    fake = LifecycleAPI()
    fake.checks = [dict(id=11, name="security", check_suite={"id": 300}, status=status, conclusion=conclusion)]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]


@pytest.mark.parametrize("status,conclusion", [("in_progress", None), ("completed", "failure")])
@pytest.mark.parametrize("name", ["test", "agent/light-checks"])
def test_a_check_run_that_only_shows_a_run_is_no_check(name, status, conclusion):
    """ADR-3794: the App's display neither holds Ready nor stands in for a check; its verdict does."""
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    own = {"id": 6080269, "slug": "dfx-agent"}
    shown = dict(id=11, name=name, check_suite={"id": 300, "app": own}, status=status, conclusion=conclusion, app=own)
    fake.checks = [shown]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]
    other = {"id": 6080269, "slug": "other-ci"}
    for check in ({"name": "agent/approval"}, {"app": other}, {"check_suite": {"id": 300, "app": other}},
                  {"check_suite": {"id": 300, "app": {"id": 777}}}):
        fake = LifecycleAPI()
        fake.checks = [{**shown, **check}]
        reconcile_pull(fake.api(), REPO, 1)
        assert fake.transitions == [True]


@pytest.mark.parametrize("newer,ready", [
    ({"id": 6080269, "slug": "other-ci"}, False),
    ({"id": 777, "slug": "dfx-agent"}, False),
    ({"slug": "vendor"}, False),
    (None, False),
    ({"id": 777}, True),
    ({"id": 777, "slug": "vendor"}, True),
])
def test_a_required_check_is_replaced_only_by_a_newer_run_of_its_app(newer, ready):
    """Review 2 of #4535 and #4560: the pass of a run that does not prove its App hid the required check that was
    skipped, also where it carries the App's ID beside the slug of the one App."""
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        dict(id=ident, name="Test", check_suite={"id": 201}, status="completed", conclusion=conclusion, app=app)
        for ident, conclusion, app in ((40, "skipped", {"id": 777}), (41, "success", newer))
    ]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == ([False] if ready else [])
    red = f"Required CI check not green: {PATH} / Test" in result.lifecycle["reasons"]
    assert red is not ready


@pytest.mark.parametrize("newer,suite,ready", [
    ({"id": 777, "slug": "dfx-agent"}, None, False),
    ({"id": 777}, {"id": 6080269}, False),
    (None, None, False),
    (None, {"id": 777}, True),
    ({"id": 777, "slug": "vendor"}, None, True),
])
def test_an_independent_failure_is_replaced_only_by_a_newer_run_of_its_app(newer, suite, ready):
    """Review 2 of #4560: the second loop read the App's ID alone as well."""
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.checks = [
        dict(id=ident, name="security", check_suite={"id": 300, "app": of_suite}, status="completed",
             conclusion=conclusion, app=app)
        for ident, conclusion, app, of_suite in ((40, "failure", {"id": 777}, None), (41, "success", newer, suite))
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == ([False] if ready else [])


@pytest.mark.parametrize(
    "name,conclusion",
    [
        ("Analyze (${{ matrix.language }})", "skipped"),
        ("Analyze (${{ matrix.language }})", "neutral"),
        ("security", "skipped"),
        ("security", "neutral"),
    ],
)
def test_optional_skipped_check_does_not_block_ready(name, conclusion):
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.checks = [
        dict(id=11, name=name, check_suite={"id": 300}, status="completed", conclusion=conclusion),
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_unexpanded_skipped_placeholder_does_not_hide_failed_expanded_job():
    fake = LifecycleAPI()
    fake.checks = [
        dict(
            id=11,
            name="Analyze (${{ matrix.language }})",
            check_suite={"id": 300},
            status="completed",
            conclusion="skipped",
        ),
        dict(
            id=12,
            name="Analyze (javascript-typescript)",
            check_suite={"id": 301},
            status="completed",
            conclusion="failure",
        ),
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]


def test_leftover_unexpanded_skip_with_later_expanded_success_is_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.checks = [
        dict(
            id=11,
            name="Analyze (${{ matrix.language }})",
            check_suite={"id": 300},
            status="completed",
            conclusion="skipped",
        ),
        dict(
            id=12,
            name="Analyze (javascript-typescript)",
            check_suite={"id": 301},
            status="completed",
            conclusion="success",
        ),
        dict(
            id=13,
            name="Analyze (actions)",
            check_suite={"id": 301},
            status="completed",
            conclusion="success",
        ),
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_is_unexpanded_github_expression():
    from agent_cli.pr_lifecycle import is_unexpanded_github_expression
    assert is_unexpanded_github_expression("Analyze (${{ matrix.language }})") is True
    assert is_unexpanded_github_expression("Analyze (javascript-typescript)") is False
    assert is_unexpanded_github_expression(None) is False


def test_commit_status_pending_blocks():
    fake = LifecycleAPI()
    fake.statuses.append({"sha": HEAD, "context": "external", "state": "pending"})
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]


@pytest.mark.parametrize("state", ["pending", "failure", "error"])
def test_the_hubs_entry_of_the_light_checks_does_not_block(state):
    """ADR-2915: the status `agent/light-checks` says how the checks are and is none of them: the pull request stays
    ready, where every other status of that state makes it a draft (`test_commit_status_pending_blocks`)."""
    fake = LifecycleAPI()
    fake.statuses.append({"sha": HEAD, "context": "agent/light-checks", "state": state})
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []


@pytest.mark.parametrize("labels,base,expected", [([], "develop", False), (["full"], "develop", True), ([], "release", True)])
def test_conditional_required_workflow_uses_repo_branch_or_label(labels, base, expected):
    from agent_cli.pr_lifecycle import ci_state
    from agent_cli.a38_guard import assess_pull
    fake = LifecycleAPI()
    fake.config["lifecycle"]["conditional_workflows"] = [{"workflow": ".github/workflows/security.yml", "base_branches": ["release"], "labels_any": ["full"]}]
    assessment = assess_pull(fake.api(), REPO, 1)
    assessment.base_ref = base
    reasons, _ = ci_state(fake.api(), assessment, fake.config["lifecycle"], {"labels": [{"name": n} for n in labels]})
    assert any("Missing required CI" in r for r in reasons) is expected


LINT = ".github/workflows/lint.yml"


@pytest.mark.parametrize("older,blocks", [("failure", True), ("success", False)])
def test_a_skipped_run_of_another_label_does_not_hide_the_older_run(older, blocks):
    """A label the workflow ignores starts a run whose job is skipped (ADR-863): the older run that did run decides."""
    from agent_cli.pr_lifecycle import ci_state
    from agent_cli.a38_guard import assess_pull
    fake = LifecycleAPI()
    fake.runs.append(fake.run(id=120, path=LINT, check_suite_id=220, conclusion=older,
                              created_at="2026-09-04T00:00:00Z"))
    fake.runs.append(fake.run(id=121, path=LINT, check_suite_id=221, conclusion="skipped",
                              created_at="2026-09-06T00:00:00Z"))
    fake.checks = [dict(id=30, name="lint", check_suite={"id": 220}, status="completed", conclusion=older),
                   dict(id=31, name="lint", check_suite={"id": 221}, status="completed", conclusion="skipped")]
    assessment = assess_pull(fake.api(), REPO, 1)
    reasons, latest = ci_state(fake.api(), assessment, fake.config["lifecycle"], fake.pull)
    assert latest[LINT]["id"] == 120
    assert (f"CI not green: {LINT} (failure)" in reasons) is blocks
    assert any("lint" in reason for reason in reasons) is blocks


def test_a_skipped_required_run_does_not_hide_its_older_success():
    from agent_cli.pr_lifecycle import ci_state
    from agent_cli.a38_guard import assess_pull
    fake = LifecycleAPI()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.runs.append(fake.run(id=122, check_suite_id=222, conclusion="skipped", created_at="2026-09-06T00:00:00Z"))
    fake.checks = [dict(id=32, name="Test", check_suite={"id": 201}, status="completed", conclusion="success"),
                   dict(id=33, name="Test", check_suite={"id": 222}, status="completed", conclusion="skipped")]
    assessment = assess_pull(fake.api(), REPO, 1)
    reasons, latest = ci_state(fake.api(), assessment, fake.config["lifecycle"], fake.pull)
    assert latest[PATH]["check_suite_id"] == 201
    assert reasons == []


def test_only_skipped_runs_still_decide():
    """No run of the workflow ran a job: the newest skipped run decides, and a required workflow stays not green."""
    from agent_cli.pr_lifecycle import ci_state
    from agent_cli.a38_guard import assess_pull
    fake = LifecycleAPI()
    fake.runs[0].update(conclusion="skipped")
    fake.runs.append(fake.run(id=123, check_suite_id=223, conclusion="skipped", created_at="2026-09-06T00:00:00Z"))
    assessment = assess_pull(fake.api(), REPO, 1)
    reasons, latest = ci_state(fake.api(), assessment, fake.config["lifecycle"], fake.pull)
    assert latest[PATH]["id"] == 123
    assert f"CI not green: {PATH} (skipped)" in reasons


@pytest.mark.parametrize("conclusion", [None, "skipped", "failure", "success"])
def test_successful_workflow_cannot_hide_a_missing_or_skipped_required_test(conclusion):
    fake = LifecycleAPI()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    if conclusion:
        fake.checks = [{"id": 22, "name": "Test", "check_suite": {"id": 201}, "status": "completed", "conclusion": conclusion}]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == ([] if conclusion == "success" else [True])


@pytest.mark.parametrize(
    "check_name,required,expect",
    [
        ("Full-stack E2E", "Full-stack E2E", True),
        ("Full-stack E2E / Full-stack E2E", "Full-stack E2E", True),
        ("Full-stack E2E / smoke", "Full-stack E2E", True),
        ("Testing", "Test", False),
        ("Test extra", "Test", False),
        (None, "Test", False),
        ("Test", "", False),
    ],
)
def test_required_check_matches_reusable_workflow_names(check_name, required, expect):
    from agent_cli.pr_lifecycle import required_check_matches
    assert required_check_matches(check_name, required) is expect


def test_reusable_prefix_unexpanded_placeholder_does_not_hide_expanded_success():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["CodeQL"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 30,
            "name": "CodeQL / Analyze (${{ matrix.language }})",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        },
        {
            "id": 31,
            "name": "CodeQL / Analyze (actions)",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "success",
        },
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_reusable_prefix_cannot_hide_a_skipped_sibling_required_job():
    fake = LifecycleAPI()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 30,
            "name": "Full-stack E2E / setup",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "success",
        },
        {
            "id": 22,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        },
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]


def _e2e_named_policy_and_report(fake: LifecycleAPI) -> None:
    from test_a38_guard import BASE as POLICY_SHA
    from test_a38_guard import _policy
    policy = _policy()
    policy["jobs"][0]["name"] = "Full-stack E2E"
    fake.files[(POLICY_SHA, ".github/a38.json")] = json.dumps(policy).encode()
    fake.pull["base"]["repo"]["private"] = True
    fake.comments = [c for c in fake.comments if c.get("user", {}).get("id") != AUTHOR_ID]
    fake.add_author_report(
        _report_comment(
            private=True,
            extra_runs=[
                {
                    "id": "pytest",
                    "name": "Full-stack E2E",
                    "command": "pytest",
                    "result": "pass",
                    "exit_code": 0,
                    "duration_s": 1.0,
                    "timeout_s": 600,
                }
            ],
        ),
        updated_at="2026-09-05T12:00:00Z",
        cid=21,
    )


def test_skipped_github_e2e_is_ready_when_a38_e2e_passed():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    _e2e_named_policy_and_report(fake)
    fake.checks = [
        {
            "id": 22,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        }
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_failed_github_e2e_still_blocks_when_a38_e2e_passed():
    fake = LifecycleAPI()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    _e2e_named_policy_and_report(fake)
    fake.checks = [
        {
            "id": 22,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "failure",
        }
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]


def test_pytest_only_a38_does_not_waive_skipped_e2e():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.pull["base"]["repo"]["private"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.comments = [c for c in fake.comments if c.get("user", {}).get("id") != AUTHOR_ID]
    fake.add_author_report(
        _report_comment(private=True),
        updated_at="2026-09-05T12:00:00Z",
        cid=21,
    )
    fake.checks = [
        {
            "id": 22,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        }
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []


def test_reusable_workflow_required_check_name_allows_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 22,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "success",
        }
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_readme_only_accepts_skipped_required_test_for_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 22,
            "name": "Test",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        }
    ]
    fake.pull_files = [{"filename": "README.md", "status": "modified"}]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_markdown_only_accepts_skipped_required_test_for_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 22,
            "name": "Test",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        }
    ]
    fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_guard_docs_only_accepts_skipped_required_test_for_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 22,
            "name": "Test",
            "check_suite": {"id": 201},
            "status": "completed",
            "conclusion": "skipped",
        }
    ]
    fake.pull_files = [
        {"filename": ".github/workflows/a38-guard.yml", "status": "modified"},
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_guard_docs_only_accepts_missing_required_e2e_for_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = []
    fake.pull_files = [
        {"filename": ".github/workflows/a38-guard.yml", "status": "modified"},
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_guard_docs_only_accepts_required_e2e_on_a_different_suite():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 40,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 999},
            "status": "completed",
            "conclusion": "success",
        },
    ]
    fake.pull_files = [
        {"filename": ".github/workflows/a38-guard.yml", "status": "modified"},
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_guard_docs_only_accepts_skipped_nested_e2e_on_a_different_suite():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = [
        {
            "id": 41,
            "name": "Full-stack E2E / Full-stack E2E",
            "check_suite": {"id": 999},
            "status": "completed",
            "conclusion": "skipped",
        },
    ]
    fake.pull_files = [
        {"filename": ".github/workflows/a38-guard.yml", "status": "modified"},
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_guard_docs_skipped_required_workflow_still_blocks_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.runs[0].update(conclusion="skipped")
    fake.pull_files = [
        {"filename": ".github/workflows/a38-guard.yml", "status": "modified"},
    ]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []
    assert fake.pull["draft"] is True


def test_product_pr_missing_required_e2e_still_blocks_auto_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Full-stack E2E"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks = []
    fake.pull_files = [{"filename": "src/app.ts", "status": "modified"}]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []
    assert fake.pull["draft"] is True


def test_dry_run_is_read_only():
    fake = LifecycleAPI()
    fake.runs.clear()
    result = reconcile_pull(fake.api(), REPO, 1, dry_run=True)
    assert result.lifecycle["action"] == "draft"
    assert not fake.transitions and not fake.writes


def test_graphql_error_is_not_a_successful_transition():
    fake = LifecycleAPI()
    fake.runs.clear()
    fake.graphql_error = True
    with pytest.raises(GuardError, match="denied"):
        reconcile_pull(fake.api(), REPO, 1)
    assert not fake.transitions
    assert all('"phase": "applied"' not in c["body"] for c in fake.comments)


def test_ready_mutation_http_200_with_unchanged_draft_fails_closed():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.graphql_noop_ready = True
    with pytest.raises(GuardError, match="contents: write"):
        reconcile_pull(fake.api(), REPO, 1)
    assert not fake.transitions
    assert fake.pull["draft"] is True


def test_ready_mutation_non_boolean_is_draft_fails_closed():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.graphql_noop_ready_null = True
    with pytest.raises(GuardError, match=r"isDraft=None"):
        reconcile_pull(fake.api(), REPO, 1)
    assert not fake.transitions
    assert fake.pull["draft"] is True
    assert all('"phase": "applied"' not in c["body"] for c in fake.comments)


def test_graphql_error_still_approves_then_fails_closed():
    fake = LifecycleAPI()
    fake.runs[0].update(status="completed", conclusion="action_required")
    fake.graphql_error = True
    with pytest.raises(GuardError, match="mutation failed"):
        reconcile_pull(fake.api(), REPO, 1)
    assert fake.posts == [101]
    assert not fake.transitions
    states = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert states and '"phase": "planned"' in states[-1]["body"]
    assert '"phase": "applied"' not in states[-1]["body"]


def test_unchanged_draft_state_still_approves_waiting_fork_run():
    fake = LifecycleAPI()
    fake.runs[0].update(status="completed", conclusion="action_required")
    fake.graphql_noop_draft = True
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.workflow_approvals == [
        {"run_id": 101, "workflow": PATH, "head": HEAD, "status": "approved"}
    ]
    assert fake.posts == [101]
    assert result.lifecycle["action"] == "unchanged"
    assert not fake.pull["draft"] and not fake.transitions
    states = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert states and '"phase": "applied"' in states[-1]["body"]
    assert '"state": "ready"' in states[-1]["body"]
    assert '"phase": "planned"' not in states[-1]["body"]


def test_changed_head_during_ready_restore_noop_fails_closed():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.mutate_during_transition = True
    fake.graphql_noop_draft = True
    with pytest.raises(GuardError, match="Draft restore did not take effect"):
        reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False]


def test_changed_head_during_ready_is_restored_to_draft():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.mutate_during_transition = True
    with pytest.raises(GuardError, match="restored Draft"):
        reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [False, True]


def test_graphql_ready_without_rest_draft_fails_closed():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.graphql_ready_without_rest = True
    with pytest.raises(GuardError, match=r"REST draft.*intended Ready/Draft state"):
        reconcile_pull(fake.api(), REPO, 1)
    assert fake.pull["draft"] is True
    assert all('"phase": "applied"' not in c["body"] for c in fake.comments)


def test_graphql_ready_with_non_bool_rest_draft_fails_closed():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.own_authorization()
    fake.graphql_ready_without_rest = True
    original = fake.request_fn

    def request(method, url, body=None):
        status, data, headers = original(method, url, body)
        if method == "POST" and urlparse(url).path == "/graphql":
            raw = body.decode() if isinstance(body, (bytes, bytearray)) else (body or "")
            if "markPullRequestReadyForReview" in raw:
                fake.pull["draft"] = "ready"
        return status, data, headers

    fake.request_fn = request
    with pytest.raises(GuardError, match=r"REST draft.*intended Ready/Draft state"):
        reconcile_pull(fake.api(), REPO, 1)
    assert fake.pull["draft"] == "ready"
    assert all('"phase": "applied"' not in c["body"] for c in fake.comments)


def test_comment_failure_is_repaired_without_repeating_transition():
    fake = LifecycleAPI()
    fake.runs.clear()
    fake.fail_comment_once = True
    with pytest.raises(GuardError, match="comment HTTP 503"):
        reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]
    reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == [True]
    comments = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert len(comments) == 1 and '"phase": "applied"' in comments[0]["body"]


@pytest.mark.parametrize("change", [
    {"enabled": "true"}, {"auto_ready": 1}, {"unknown": True},
    {"required_workflows": []}, {"required_workflows": [PATH, PATH]},
    {"required_workflows": [GUARD]}, {"ignored_workflows": ["*.yml"]},
])
def test_lifecycle_config_is_strict(change):
    fake = LifecycleAPI()
    fake.config["lifecycle"].update(change)
    with pytest.raises(PrGuardConfigError):
        load_pr_guard_config(json.dumps(fake.config))


def test_no_write_ready_with_in_progress_ci_still_drafts():
    fake = LifecycleAPI()
    fake.runs[0].update(status="in_progress", conclusion=None)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert fake.pull["draft"]


@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", None),
    ("completed", "failure"),
])
def test_markdown_only_ready_does_not_hold_against_red_or_pending_ci(status, conclusion):
    fake = LifecycleAPI()
    fake.pull["draft"] = False
    fake.pull_files = [{"filename": "docs/guide.md", "status": "modified"}]
    fake.runs[0].update(status=status, conclusion=conclusion)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.write_ready
    assert result.write_ready_reason == "markdown-only change set"
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert fake.pull["draft"]


@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", None),
    ("completed", "failure"),
])
def test_guard_docs_only_ready_does_not_hold_against_red_or_pending_ci(status, conclusion):
    fake = LifecycleAPI()
    fake.pull["draft"] = False
    fake.pull_files = [{"filename": ".github/workflows/a38-guard.yml", "status": "modified"}]
    fake.runs[0].update(status=status, conclusion=conclusion)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.write_ready
    assert result.write_ready_reason == "guard-docs change set"
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert fake.pull["draft"]


@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", None),
    ("completed", "failure"),
])
def test_write_author_ready_holds_against_red_or_pending_ci(status, conclusion):
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    fake.runs[0].update(status=status, conclusion=conclusion)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.ok and result.status == "pass"
    assert result.write_ready
    assert result.lifecycle["action"] == "unchanged"
    assert result.lifecycle["reasons"]
    assert fake.transitions == []
    assert not fake.pull["draft"]


def test_write_author_ready_missing_review_returns_to_draft():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.satisfy_review = False
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert "Review completion missing" in result.lifecycle["reasons"]
    assert fake.pull["draft"]
    body = "\n".join(comment.get("body", "") for comment in fake.comments)
    assert "the review completion is missing or invalid" in body
    assert "CI is not green" not in body


def _author_second_run(*, blocks_merge: bool, defects: int) -> dict:
    payload = _v2_second(blocks_merge=blocks_merge, defects=defects)
    payload["head"] = HEAD
    return {
        "id": 4242,
        "created_at": "2099-06-01T00:00:00Z",
        "updated_at": "2099-06-01T00:00:00Z",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
        "body": _body(payload, passes=1),
    }


def _write_author(fake: LifecycleAPI) -> None:
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }


def test_visible_transition_sentences_missing_second_review_only():
    en, de = visible_transition_sentences({
        "state": "draft",
        "reasons": [SECOND_REVIEW_MISSING],
    })
    assert en == (
        "This pull request is back in Draft because the second review comment is missing. "
        "One review is enough only when the pull request opener is listed in "
        "one_review_authors in the trusted .github/pr-guard.json on the default branch. "
        "A missing file, a missing key, or an empty list keeps two reviews required. "
        "An entry that exists only on the pull request head does not count."
    )
    assert de == (
        "Dieser Pull Request steht wieder auf Draft, weil der zweite Review-Kommentar fehlt. "
        "Ein Review reicht nur, wenn der PR-Eröffner in one_review_authors der "
        "vertrauenswürdigen .github/pr-guard.json auf dem Default-Branch steht. "
        "Fehlt die Datei, der Schlüssel, oder ist die Liste leer, bleiben zwei Reviews Pflicht. "
        "Ein Eintrag nur im PR-Head zählt nicht."
    )
    assert "the review completion is missing or invalid" not in en
    assert "CI" not in en


def test_write_author_ready_missing_second_review_returns_to_draft():
    fake = LifecycleAPI()
    _write_author(fake)
    fake.include_second_review = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.write_ready
    assert result.write_ready_reason == "author has write"
    assert result.lifecycle["action"] == "draft"
    assert SECOND_REVIEW_MISSING in result.lifecycle["reasons"]
    assert LIFECYCLE_REASON not in result.lifecycle["reasons"]
    assert BLOCKING_REVIEW_REASON not in result.lifecycle["reasons"]
    assert fake.pull["draft"]
    assert fake.transitions == [True]
    body = "\n".join(comment.get("body", "") for comment in fake.comments)
    assert "the second review comment is missing" in body
    assert "der zweite Review-Kommentar fehlt" in body
    assert "the review completion is missing or invalid" not in body


def test_write_author_ready_blocking_second_run_returns_to_draft():
    fake = LifecycleAPI()
    _write_author(fake)
    fake.comments.append(_author_second_run(blocks_merge=True, defects=2))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.write_ready
    assert result.write_ready_reason == "author has write"
    assert result.lifecycle["action"] == "draft"
    assert BLOCKING_REVIEW_REASON in result.lifecycle["reasons"]
    assert LIFECYCLE_REASON not in result.lifecycle["reasons"]
    assert fake.pull["draft"]
    assert fake.transitions == [True]
    body = "\n".join(comment.get("body", "") for comment in fake.comments)
    assert "the second review found defects that must be fixed" in body
    assert "der zweite Review Mängel gefunden hat, die behoben werden müssen" in body
    assert "the review completion is missing or invalid" not in body


def test_write_author_ready_non_blocking_second_run_stays_ready():
    fake = LifecycleAPI()
    _write_author(fake)
    fake.comments.append(_author_second_run(blocks_merge=False, defects=1))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.review_ok
    assert result.lifecycle["action"] == "unchanged"
    assert BLOCKING_REVIEW_REASON not in result.lifecycle["reasons"]
    assert fake.transitions == []
    assert not fake.pull["draft"]


def test_review_fail_clears_then_auto_ready_on_valid_review():
    fake = LifecycleAPI()
    fake.satisfy_review = False
    first = reconcile_pull(fake.api(), REPO, 1)
    assert first.lifecycle["action"] == "draft"
    assert fake.pull["draft"]
    enforce = status_context_enforce("develop")
    matching = [s for s in fake.statuses if s.get("context") == enforce]
    assert matching
    assert matching[0]["state"] == "failure"
    assert (matching[0].get("description") or "").startswith("review_fail:")
    fake.satisfy_review = True
    second = reconcile_pull(fake.api(), REPO, 1)
    assert second.lifecycle["action"] == "ready"
    assert fake.transitions[-1] is False
    matching = [s for s in fake.statuses if s.get("context") == enforce]
    assert matching
    assert matching[0]["state"] == "success"


def test_write_author_ready_conflicts_return_to_draft_and_do_not_restore():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    fake.pull["mergeable"] = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert fake.pull["draft"]
    follow = reconcile_pull(fake.api(), REPO, 1)
    assert follow.lifecycle["action"] == "unchanged"
    assert fake.transitions == [True]
    assert fake.pull["draft"]


def test_write_author_ready_graphql_conflicting_returns_to_draft():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    fake.pull["mergeable"] = None
    fake.graphql_mergeable = "CONFLICTING"
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert fake.pull["draft"]


def test_graphql_unknown_does_not_invent_conflicts_on_write_ready():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    fake.pull["mergeable"] = None
    fake.graphql_mergeable = "UNKNOWN"
    result = reconcile_pull(fake.api(), REPO, 1)
    assert fake.transitions == []
    assert not fake.pull["draft"]
    assert "Merge conflicts" not in result.lifecycle["reasons"]


@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", None),
    ("completed", "failure"),
    ("completed", "success"),
])
def test_write_hold_after_conflicts_disappear_on_reread_keeps_ready(status, conclusion, monkeypatch):
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    fake.runs[0].update(status=status, conclusion=conclusion)
    fake.pull["mergeable"] = False
    conflict_reads = []
    real = pr_lifecycle._has_merge_conflicts

    def wrapped(api, pull):
        found = real(api, pull)
        conflict_reads.append(found)
        if found:
            fake.pull["mergeable"] = True
        return found

    monkeypatch.setattr(pr_lifecycle, "_has_merge_conflicts", wrapped)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.transitions == []
    assert not fake.pull["draft"]
    assert conflict_reads == [True, False]
    states = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    assert states and '"phase": "applied"' in states[-1]["body"]
    assert '"state": "ready"' in states[-1]["body"]


@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", None),
    ("completed", "failure"),
])
def test_write_author_ready_conflicts_with_red_ci_still_draft(status, conclusion):
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.permissions["author"] = {
        "permission": "write",
        "user": {"id": AUTHOR_ID, "login": "author", "type": "User"},
    }
    fake.runs[0].update(status=status, conclusion=conclusion)
    fake.pull["mergeable"] = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert fake.pull["draft"]
    follow = reconcile_pull(fake.api(), REPO, 1)
    assert follow.lifecycle["action"] == "unchanged"
    assert fake.transitions == [True]
    assert fake.pull["draft"]


def test_auto_draft_then_timeline_restores_write_ready():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.runs[0].update(status="in_progress", conclusion=None)
    first = reconcile_pull(fake.api(), REPO, 1)
    assert first.lifecycle["action"] == "draft"
    assert fake.pull["draft"]
    fake.timeline = [
        {
            "event": "ready_for_review",
            "id": 2,
            "created_at": "2026-09-05T12:00:00Z",
            "actor": {"id": 3003, "login": "maintainer", "type": "User"},
        },
        # The guard's own convert_to_draft must not read as a hold.
        {
            "event": "convert_to_draft",
            "id": 3,
            "created_at": "2026-09-05T12:05:00Z",
            "actor": {"id": BOT_ID, "login": "github-actions[bot]", "type": "User"},
        },
    ]
    fake.permissions["maintainer"] = {
        "permission": "admin",
        "user": {"id": 3003, "login": "maintainer", "type": "User"},
    }
    second = reconcile_pull(fake.api(), REPO, 1)
    assert second.ok and second.write_ready_reason == "ready by write collaborator"
    assert second.lifecycle["action"] == "ready"
    assert fake.transitions[-1] is False
    assert not fake.pull["draft"]
    bodies = [c["body"] for c in fake.comments]
    assert any("write collaborator marked Ready" in b for b in bodies)


def test_human_draft_with_ready_timeline_does_not_restore():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.pull["draft"] = True
    fake.timeline = [
        {
            "event": "ready_for_review",
            "id": 2,
            "created_at": "2026-09-05T12:00:00Z",
            "actor": {"id": 3003, "login": "maintainer", "type": "User"},
        }
    ]
    fake.permissions["maintainer"] = {
        "permission": "admin",
        "user": {"id": 3003, "login": "maintainer", "type": "User"},
    }
    fake.runs[0].update(status="in_progress", conclusion=None)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.write_ready
    assert result.lifecycle["action"] == "unchanged"
    assert fake.transitions == []
    assert fake.pull["draft"]


def test_final_assessment_review_heads_name_the_evidence_used(monkeypatch):
    from agent_cli import a38_guard

    fake = LifecycleAPI()
    fake.pull["draft"] = True
    ancestor = BASE2
    real_assess = a38_guard.assess_pull
    calls = []

    def staged_assess(api, repo, number, **kwargs):
        assessed = real_assess(api, repo, number, **kwargs)
        calls.append(assessed)
        # After the planned record exists, this is the final assessment.
        if any(
            '"phase": "planned"' in (comment.get("body") or "")
            for comment in fake.comments
        ):
            assessed.review_first_head = ancestor
            assessed.review_second_head = ""
        return assessed

    monkeypatch.setattr(a38_guard, "assess_pull", staged_assess)
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "ready"
    assert calls[0].review_first_head == HEAD
    assert calls[-1].review_first_head == ancestor
    states = [c for c in fake.comments if c["body"].startswith(STATE_MARKER)]
    body = states[-1]["body"]
    payload = json.loads(body.split("```json\n", 1)[1].split("\n```", 1)[0])
    assert payload["phase"] == "applied"
    assert payload["state"] == "ready"
    assert payload["review_heads"] == [ancestor]
    assert f"`{ancestor[:12]}`" in body
    assert f"`{HEAD[:12]}`" in body


def test_hold_clears_draft_record_so_later_human_draft_does_not_restore():
    fake = LifecycleAPI()
    fake.comments.clear()
    fake.runs[0].update(status="in_progress", conclusion=None)
    first = reconcile_pull(fake.api(), REPO, 1)
    assert first.lifecycle["action"] == "draft"
    assert fake.pull["draft"]
    fake.pull["draft"] = False
    fake.timeline = [
        {
            "event": "ready_for_review",
            "id": 2,
            "created_at": "2026-09-05T12:00:00Z",
            "actor": {"id": 3003, "login": "maintainer", "type": "User"},
        }
    ]
    fake.permissions["maintainer"] = {
        "permission": "admin",
        "user": {"id": 3003, "login": "maintainer", "type": "User"},
    }
    second = reconcile_pull(fake.api(), REPO, 1)
    assert second.lifecycle["action"] == "unchanged"
    assert not fake.pull["draft"]
    fake.pull["draft"] = True
    third = reconcile_pull(fake.api(), REPO, 1)
    assert third.write_ready
    assert third.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"]


def test_non_allowlisted_hold_is_approved_and_blocks_until_green():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.cancel_clears_hold = False
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="action_required",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "workflow:approve:202" in result.writes
    assert result.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"] is True
    assert fake.transitions == []
    assert "CI not green: .github/workflows/live-e2e.yml (queued)" in result.lifecycle["reasons"]
    assert fake.cancels == []


def test_non_allowlisted_hold_is_approved_when_cancel_would_clear():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="action_required",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "workflow:approve:202" in result.writes
    assert result.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"] is True
    assert fake.transitions == []
    assert "CI not green: .github/workflows/live-e2e.yml (queued)" in result.lifecycle["reasons"]
    assert fake.cancels == []


def test_merge_commit_hold_blocks_ready_until_it_finishes():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.runs[0].update(status="completed", conclusion="action_required", head_sha=merge)
    fake.cancel_clears_hold = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "workflow:approve:101" in result.writes
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert "CI not green: .github/workflows/test.yml (queued)" in result.lifecycle["reasons"]
    assert not any(str(reason).startswith("Missing required CI") for reason in result.lifecycle["reasons"])


def test_merge_commit_required_check_is_read_from_that_commit():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.pull["draft"] = True
    fake.runs[0].update(
        head_sha=merge,
        status="completed",
        conclusion="success",
        check_suite_id=401,
    )
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks_by_sha[merge] = [{
        "id": 22,
        "name": "Test",
        "check_suite": {"id": 401},
        "status": "completed",
        "conclusion": "success",
    }]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "ready"
    assert fake.transitions == [False]
    assert not any("Required CI check not green" in str(reason) for reason in result.lifecycle["reasons"])


def test_merge_commit_required_check_failure_blocks_ready():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.pull["draft"] = True
    fake.runs[0].update(
        head_sha=merge,
        status="completed",
        conclusion="success",
        check_suite_id=401,
    )
    fake.config["lifecycle"]["required_checks"] = {PATH: ["Test"]}
    fake.set_pr_guard_config(fake.config)
    fake.checks_by_sha[merge] = [{
        "id": 22,
        "name": "Test",
        "check_suite": {"id": 401},
        "status": "completed",
        "conclusion": "failure",
    }]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.transitions == []
    assert "Required CI check not green: .github/workflows/test.yml / Test" in result.lifecycle["reasons"]


def test_merge_commit_status_pending_blocks_ready():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.runs[0].update(
        head_sha=merge,
        status="completed",
        conclusion="success",
        check_suite_id=401,
    )
    fake.statuses.append({"sha": merge, "context": "external", "state": "pending"})
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "CI status not green: external (pending)" in result.lifecycle["reasons"]
    assert fake.transitions == [True]


def test_success_on_one_sha_does_not_hide_a_failure_on_the_other():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.checks_by_sha[HEAD] = [{
        "id": 10,
        "name": "lint",
        "check_suite": {"id": 900},
        "status": "completed",
        "conclusion": "failure",
    }]
    fake.checks_by_sha[merge] = [{
        "id": 20,
        "name": "lint",
        "check_suite": {"id": 901},
        "status": "completed",
        "conclusion": "success",
    }]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "CI check not green: lint (failure)" in result.lifecycle["reasons"]
    assert fake.transitions == [True]


def test_failure_on_the_merge_sha_is_not_hidden_by_a_newer_head_success():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.checks_by_sha[HEAD] = [{
        "id": 20,
        "name": "lint",
        "check_suite": {"id": 901},
        "status": "completed",
        "conclusion": "success",
    }]
    fake.checks_by_sha[merge] = [{
        "id": 10,
        "name": "lint",
        "check_suite": {"id": 900},
        "status": "completed",
        "conclusion": "failure",
    }]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "CI check not green: lint (failure)" in result.lifecycle["reasons"]
    assert fake.transitions == [True]


def test_merge_sha_run_without_head_repository_fails_closed():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.runs[0].update(head_sha=merge, status="completed", conclusion="success")
    fake.runs[0].pop("head_repository")
    with pytest.raises(GuardError, match="workflow run head repository missing"):
        reconcile_pull(fake.api(), REPO, 1)


def test_base_repository_merge_sha_failure_does_not_hide_head_success():
    fake = LifecycleAPI()
    merge = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
    fake.pull["merge_commit_sha"] = merge
    fake.pull["draft"] = True
    fake.runs.append(fake.run(
        id=501,
        head_sha=merge,
        conclusion="failure",
        status="completed",
        created_at="2026-09-05T13:00:00Z",
        head_repository={"full_name": REPO},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "ready"
    assert fake.transitions == [False]
    assert not any("test.yml" in str(reason) for reason in result.lifecycle["reasons"])


def test_non_allowlisted_failure_still_blocks_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="failure",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"] is True
    assert fake.transitions == []
    assert "CI not green: .github/workflows/live-e2e.yml (failure)" in result.lifecycle["reasons"]
    assert fake.cancels == []


def test_non_allowlisted_cancel_after_job_started_still_blocks_ready():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="cancelled",
        status="completed",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    fake.jobs_by_run[202] = [{"id": 1, "name": "e2e"}]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"] is True
    assert fake.transitions == []
    assert "CI not green: .github/workflows/live-e2e.yml (cancelled)" in result.lifecycle["reasons"]
    assert fake.cancels == []


def test_required_workflow_hold_is_approved_and_still_blocks_when_not_allowlisted():
    fake = LifecycleAPI()
    fake.runs[0].update(status="completed", conclusion="action_required")
    fake.config["workflow_approval"]["workflows"] = [".github/workflows/other.yml"]
    fake.set_pr_guard_config(fake.config)
    fake.cancel_clears_hold = False
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "workflow:approve:101" in result.writes
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert "CI not green: .github/workflows/test.yml (queued)" in result.lifecycle["reasons"]


def test_approved_newer_hold_waits_instead_of_keeping_the_older_failure():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.cancel_clears_hold = False
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="failure",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    fake.runs.append(fake.run(
        id=203,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="action_required",
        run_attempt=1,
        created_at="2026-09-05T13:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "workflow:approve:203" in result.writes
    assert "workflow:approve:202" not in result.writes
    assert result.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"] is True
    assert fake.transitions == []
    assert "CI not green: .github/workflows/live-e2e.yml (queued)" in result.lifecycle["reasons"]
    assert fake.cancels == []


@pytest.mark.parametrize("hold_conclusion", ["action_required", "cancelled"])
def test_newer_failure_wins_over_older_non_allowlisted_hold(hold_conclusion):
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion=hold_conclusion,
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    fake.runs.append(fake.run(
        id=203,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="failure",
        run_attempt=1,
        created_at="2026-09-05T13:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "unchanged"
    assert fake.pull["draft"] is True
    assert fake.transitions == []
    assert "CI not green: .github/workflows/live-e2e.yml (failure)" in result.lifecycle["reasons"]


def test_newer_success_wins_over_older_failure():
    fake = LifecycleAPI()
    fake.pull["draft"] = True
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="failure",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    fake.runs.append(fake.run(
        id=203,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="success",
        run_attempt=1,
        created_at="2026-09-05T13:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "ready"
    assert fake.transitions == [False]
    assert "CI not green: .github/workflows/live-e2e.yml (failure)" not in result.lifecycle["reasons"]


def test_allowlisted_cancelled_zero_job_hold_still_blocks_ready():
    fake = LifecycleAPI()
    fake.config["workflow_approval"]["workflows"] = [PATH, ".github/workflows/live-e2e.yml"]
    fake.set_pr_guard_config(fake.config)
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="cancelled",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert "CI not green: .github/workflows/live-e2e.yml (cancelled)" in result.lifecycle["reasons"]


def test_approval_disabled_cancelled_zero_job_hold_still_blocks_ready():
    fake = LifecycleAPI()
    fake.config["workflow_approval"]["enabled"] = False
    fake.config["lifecycle"]["auto_ready"] = False
    fake.set_pr_guard_config(fake.config)
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="cancelled",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.lifecycle["action"] == "draft"
    assert fake.transitions == [True]
    assert "CI not green: .github/workflows/live-e2e.yml (cancelled)" in result.lifecycle["reasons"]


@pytest.mark.parametrize("status,body", [
    (500, {}),
    (404, {}),
    (200, {"total_count": "0", "jobs": []}),
    (200, {"total_count": -1, "jobs": []}),
    (200, {"total_count": 0, "jobs": {"id": 1}}),
    (200, {"total_count": 0, "jobs": [{"id": 1}]}),
    (200, []),
])
def test_malformed_workflow_job_inventory_fails_closed(status, body):
    fake = LifecycleAPI()
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="cancelled",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    fake.jobs_override[202] = (status, body)
    with pytest.raises(GuardError, match="workflow job inventory invalid"):
        reconcile_pull(fake.api(), REPO, 1)


def test_nonzero_job_total_with_empty_list_is_started():
    fake = LifecycleAPI()
    fake.runs.append(fake.run(
        id=202,
        path=".github/workflows/live-e2e.yml",
        event="pull_request",
        head_sha=HEAD,
        conclusion="cancelled",
        run_attempt=1,
        created_at="2026-09-05T12:00:00Z",
        pull_requests=[],
        head_repository={"full_name": "author/public-app"},
    ))
    fake.jobs_override[202] = (200, {"total_count": 1, "jobs": []})
    result = reconcile_pull(fake.api(), REPO, 1)
    assert "CI not green: .github/workflows/live-e2e.yml (cancelled)" in result.lifecycle["reasons"]
    # The pre-mutation re-read classifies the same run again, so there is one inventory read per ci_state call and no second page.
    assert fake.jobs_gets == [202, 202]


HUMAN = {"id": 42, "login": "TaprootFreak", "type": "User"}
AUTHOR = {"id": 315477232, "login": "TaprootFreakAI", "type": "User"}
BOT_ACTOR = {"id": 41898282, "login": "github-actions[bot]", "type": "Bot"}


def _approval_without_auto_approve() -> ApprovalAPI:
    fake = ApprovalAPI()
    fake.config["workflow_approval"]["enabled"] = False
    fake.set_pr_guard_config(fake.config)
    return fake


def _manual_comments(fake: ApprovalAPI) -> list[dict]:
    return [c for c in fake.comments if str(c.get("body", "")).startswith(MANUAL_MARKER + "\n")]


def _comment_record(comment: dict) -> dict:
    return json.loads(comment["body"].split("```json\n", 1)[1].split("\n```", 1)[0])


def test_manual_rerun_posts_named_comment():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(run_attempt=2, actor=AUTHOR, triggering_actor=HUMAN)]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "posted"
    assert result.manual_workflows[0]["actor_login"] == "TaprootFreak"
    assert "workflow:manual-comment" in result.writes
    assert "manual_workflows" in result.to_json()
    comments = _manual_comments(fake)
    assert len(comments) == 1
    body = comments[0]["body"]
    assert "The workflows were started manually by @TaprootFreak." in body
    assert "Die Workflows wurden von @TaprootFreak manuell aktiviert." in body
    assert "CI started manually" in body
    assert "CI manuell gestartet" in body
    record = _comment_record(comments[0])
    assert record["actor_login"] == "TaprootFreak"
    assert record["actor_id"] == 42
    assert record["runs"] == [{"run_id": 101, "workflow": PATH}]


def test_manual_bot_triggering_actor_is_not_manual():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(run_attempt=2, actor=AUTHOR, triggering_actor=BOT_ACTOR)]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []
    assert "workflow:manual-comment" not in result.writes


def test_human_rerun_without_github_login_uses_administrator_wording():
    fake = _approval_without_auto_approve()
    nameless = {"id": 99, "login": "not_a-valid--login-", "type": "User"}
    fake.runs = [fake.run(run_attempt=2, actor=AUTHOR, triggering_actor=nameless)]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "posted"
    assert result.manual_workflows[0]["actor_login"] == ""
    body = _manual_comments(fake)[0]["body"]
    assert "The workflows were started manually by an administrator." in body
    assert "Die Workflows wurden von einem Administrator manuell aktiviert." in body
    assert "CI started manually" in body
    assert "CI manuell gestartet" in body


def test_initial_pull_request_run_is_not_manual():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        run_attempt=1,
        event="pull_request",
        actor=HUMAN,
        triggering_actor=HUMAN,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []
    assert "workflow:manual-comment" not in result.writes


def test_workflow_dispatch_posts_named_comment():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        event="workflow_dispatch",
        run_attempt=1,
        triggering_actor=HUMAN,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "posted"
    assert result.manual_workflows[0]["actor_login"] == "TaprootFreak"
    body = _manual_comments(fake)[0]["body"]
    assert "The workflows were started manually by @TaprootFreak." in body
    assert "Die Workflows wurden von @TaprootFreak manuell aktiviert." in body
    assert "CI started manually" in body
    assert "CI manuell gestartet" in body


def test_repository_dispatch_posts_named_comment():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        event="repository_dispatch",
        run_attempt=1,
        triggering_actor=HUMAN,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "posted"
    assert result.manual_workflows[0]["actor_login"] == "TaprootFreak"
    body = _manual_comments(fake)[0]["body"]
    assert "The workflows were started manually by @TaprootFreak." in body
    assert "Die Workflows wurden von @TaprootFreak manuell aktiviert." in body
    assert "CI started manually" in body
    assert "CI manuell gestartet" in body


def test_different_user_ids_on_initial_pull_request_are_manual():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        run_attempt=1,
        event="pull_request",
        actor=AUTHOR,
        triggering_actor=HUMAN,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "posted"
    assert result.manual_workflows[0]["actor_login"] == "TaprootFreak"
    assert _comment_record(_manual_comments(fake)[0])["actor_login"] == "TaprootFreak"


def test_existing_manual_comment_for_this_head_is_not_posted_again():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(run_attempt=2, actor=AUTHOR, triggering_actor=HUMAN)]
    record = {
        "repo": REPO,
        "pr": 1,
        "head": HEAD,
        "base": BASE,
        "actor_login": "TaprootFreak",
        "actor_id": 42,
        "runs": [{"run_id": 101, "workflow": PATH}],
    }
    fake.comments.append({
        "id": 500,
        "user": {"id": BOT_ID},
        "body": MANUAL_MARKER + "\n```json\n" + json.dumps(record) + "\n```",
    })
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "exists"
    assert "workflow:manual-comment" not in result.writes
    assert len(_manual_comments(fake)) == 1


def test_manual_dry_run_is_planned_without_writes():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(run_attempt=2, actor=AUTHOR, triggering_actor=HUMAN)]
    result = reconcile_pull(fake.api(), REPO, 1, dry_run=True)
    assert result.manual_workflows[0]["status"] == "planned"
    assert "workflow:manual-comment" not in result.writes
    assert _manual_comments(fake) == []


def test_a38_guard_workflow_rerun_is_ignored():
    fake = _approval_without_auto_approve()
    fake.runs = [
        fake.run(
            path=".github/workflows/a38-guard.yml",
            run_attempt=2,
            actor=AUTHOR,
            triggering_actor=HUMAN,
        ),
        fake.run(
            id=102,
            path=PATH,
            run_attempt=1,
            event="pull_request",
            actor=HUMAN,
            triggering_actor=HUMAN,
        ),
    ]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []
    assert "workflow:manual-comment" not in result.writes


def test_prefixed_guard_workflow_path_is_ignored():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        path="./.github/workflows/a38-guard.yml",
        run_attempt=2,
        actor=AUTHOR,
        triggering_actor=HUMAN,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []


def test_similar_workflow_filename_is_not_treated_as_the_guard():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        path=".github/workflows/foo-a38-guard.yml",
        run_attempt=2,
        actor=AUTHOR,
        triggering_actor=HUMAN,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "posted"
    assert result.manual_workflows[0]["actor_login"] == "TaprootFreak"


def test_workflow_dispatch_by_bot_is_not_manual():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        event="workflow_dispatch",
        run_attempt=1,
        triggering_actor=BOT_ACTOR,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []


def test_run_on_another_head_is_ignored():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        run_attempt=2,
        actor=AUTHOR,
        triggering_actor=HUMAN,
        head_sha=BASE2,
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []


def test_run_linked_to_another_pull_request_is_ignored():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(
        run_attempt=2,
        actor=AUTHOR,
        triggering_actor=HUMAN,
        pull_requests=[{"number": 99, "head": {"sha": HEAD}, "base": {"sha": BASE}}],
    )]
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows == []
    assert _manual_comments(fake) == []


def test_older_manual_comment_for_this_head_still_counts_as_exists():
    fake = _approval_without_auto_approve()
    fake.runs = [fake.run(run_attempt=2, actor=AUTHOR, triggering_actor=HUMAN)]
    current = {
        "repo": REPO,
        "pr": 1,
        "head": HEAD,
        "base": BASE,
        "actor_login": "TaprootFreak",
        "actor_id": 42,
        "runs": [{"run_id": 101, "workflow": PATH}],
    }
    later = {**current, "head": BASE2}
    fake.comments.append({
        "id": 500,
        "user": {"id": BOT_ID},
        "body": MANUAL_MARKER + "\n```json\n" + json.dumps(current) + "\n```",
    })
    fake.comments.append({
        "id": 501,
        "user": {"id": BOT_ID},
        "body": MANUAL_MARKER + "\n```json\n" + json.dumps(later) + "\n```",
    })
    result = reconcile_pull(fake.api(), REPO, 1)
    assert result.manual_workflows[0]["status"] == "exists"
    assert "workflow:manual-comment" not in result.writes
    assert len(_manual_comments(fake)) == 2
