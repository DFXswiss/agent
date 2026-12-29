"""U-HUB-migrate: `compose` binds only `{database}` and `{writer}` and keeps every other brace.

`sql.SQL(text).format(...)` read the quantifier `{0,15}` of a regular expression in two migrations of #1085
(`20261214092727_device_vm_class`, `20261214122510_unheld_cost_hour`) as a placeholder, and `agent-hub migrate` failed
on every database that still had them pending (`failed migrate`, before any statement ran).
"""

from __future__ import annotations

import pytest
from psycopg import sql

from agent_hub.db.migrate import compose, load_migrations, run_migrate
from agent_hub.db.migration_files import MigrationFile
from tests.platform.hub.conftest import HubDatabase

QUANTIFIED = ("20261214092727_device_vm_class", "20261214122510_unheld_cost_hour")
OTHER_BRACES = {
    # a route named in a comment (#1148, #1303), and a quantifier the old way read as a positional placeholder (#1321)
    "20261215092422_urgency_figure": "`GET /v1/tasks/{task}`",
    "20261215135002_event_contents_cleanup": "`GET /v1/scopes/{scope_id}/removed-events`",
    "20261215193222_minted_handover": "'^[0-9a-f]{64}$'",
    # quantifiers of the central builds (ADR-538 section 4c) and of a work VM start's ticket (WORK-START), and a route
    # named in a comment of the open pull request counts (ADR-1516)
    "20261216134418_central_builds": "'^[0-9a-f]{40}$'",
    "20261217171330_core_pull_open_counts": "`GET /v1/orgs/{org}/pulls/summary`",
    "20261217193407_work_start_queue": "'^[0-9a-f]{16}$'",
    # a route named in a comment of the target filter of the audit list (ADR-1660 amendment of 2026-12-18)
    "20261218190123_audit_target": "`GET /v1/orgs/{org}/audit`",
    # the same route in the comment of the target window's expression indexes (Review 2 of #1687 and of #1709)
    "20261218203702_audit_target_action": "`GET /v1/orgs/{org}/audit` with `target` reads at most a window",
    # later routes named in comments and quantifiers of checks, which no entry listed yet: the test failed on develop
    # from 20261218133619_central_build_external on (found by Review 1 of #1851, A38 rule 5)
    "20261218133619_central_build_external": "'^sha256:[0-9a-f]{64}$'",
    "20261218173012_audit_read_wait": "`GET /v1/orgs/{org}/audit/verify`",
    "20261219082502_core_pull_intent_org_recorded": "`GET /v1/orgs/{org}/pr-intents`",
    # the closed form of the reason of a placed test VM (#1776)
    "20261219103000_run_placement": "'^[a-z][a-z0-9_]{0,63}$'",
    "20261219114809_github_app_installation": "`PUT /v1/github-identities/{id}/installation`",
    "20261219165955_deploy_mailbox": "`GET /v1/workgroups/{wg}/deploy-targets`",
    "20261219171500_merge_request_blockers": "'^[a-z][a-z0-9_]{0,39}(,[a-z][a-z0-9_]{0,39})*$'",
    # the empty JSON object default of a confirmed step's fields (ADR-1750 G1), which the old way read as a placeholder
    "20261219174500_step_confirmation": "NOT NULL DEFAULT '{}'::jsonb",
    "20261219184500_audit_task_rare": "`GET /v1/tasks/{task}`",
    "20261219191839_review_claim_model": "'^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$'",
    "20261219191842_core_pull_open_history": "`GET /v1/orgs/{org}/pulls/open-counts`",
    "20261221090500_audit_wait_writes": "`PUT /v1/orgs/{org}/pull-overview`",
    "20261221090532_github_app_head_read_installation": "`PUT /v1/github-identities/{id}/head-read-installation`",
    "20261221094500_audit_wait_open_action": "`PUT /v1/orgs/{org}/pull-overview`",
    "20261221113000_audit_wait_head_read": "`PUT /v1/github-identities/{id}/head-read-installation`",
    "20261221135740_merge_operation": "'^[a-z0-9._-]{1,100}/[a-z0-9._-]{1,100}$'",
    "20261221172108_core_review_model": "'^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$'",
    "20261221213000_github_delivery_raw": "'^[A-Za-z0-9-]{1,64}$'",
    # the device's report of a watched link named in a comment (#1968), which the old way read as the placeholder
    # `repo, number`
    "20261221213001_pr_watch_pull": "`pull {repo, number}`",
    # the closed form of GitHub's node ID of a pull request (#1939)
    "20261221230824_core_pull_node_id": "'^[A-Za-z0-9_=+/-]{1,128}$'",
    # a route named in a comment of the follow-up job of a moved parent (#1957)
    "20261222125420_task_follow": "`PUT /v1/tasks/{task}/fields`",
    # the closed form of the ticket of a placed CI check (ML-20, #2098)
    "20261222190103_ci_placement": "'^[0-9a-f]{32}$'",
    # the session prefix of a pull request's title the responsible task is matched by (#2094)
    "20261222190503_core_pull_responsible_task": "'^[0-9a-f]{8} - '",
    # the closed form of a launcher order's fault and the routes of the launcher in the check of the waiting audit rows
    # (ADR-2020, ML-03)
    "20261222201830_launcher_orders": "'/v1/device/launcher/orders/{id}/result'",
    # the same check widened again for the routes of a placed CI check (ML-20), keeping the launcher's routes
    "20261222210500_audit_wait_ci_placement": "'/v1/device/launcher/orders/{id}/result'",
    # the same check widened again for the routes of placed work VMs (ML-18), keeping the launcher's routes
    "20261222222426_work_placement": "'/v1/device/launcher/orders/{id}/result'",
    # the quantifiers of the head a pull request's count of changed files was read for (#2149)
    "20261222223012_core_pull_changed_files": "'^([0-9a-f]{40}|[0-9a-f]{64})$'",
    # the quantifiers of the mirror's checks (ADR-2032 S3a)
    "20261222201947_github_mirror": "'^([0-9a-f]{40}|[0-9a-f]{64})$'",
    # the empty list of statuses of a topic's move (V-PR2190-b, #2190)
    "20261223205700_topic_move": "NOT NULL DEFAULT '{}'",
    # the closed form of the unique name of an organization (ADR-2813)
    "20261226234000_org_unique_name": "'^[a-z0-9][a-z0-9-]{0,38}[a-z0-9]$'",
    # the check of the waiting audit rows widened again for the choice of an App's installation (ADR-1191 V52)
    "20261227044500_audit_wait_installation": "'/v1/github-identities/{id}/installation'",
    # the quantifier of an automation rule's trigger field (ADR-906), which no entry listed: the test failed on
    # develop from 20261219174512_automation_rules on (found by ADR-2032 S3b, #2243)
    "20261219174512_automation_rules": "'^[a-z][a-z0-9_]{0,62}$'",
    # the closed form of the class of a failed step of the kept task counts and the counters' route in a comment (#2196)
    "20261223094944_task_counts_kept": "'^[A-Za-z][A-Za-z0-9_]{0,63}$'",
    # the quantifiers of the commits of the mirror's check runs, statuses, workflow runs and reasons (ADR-2032 S4)
    "20261223164829_github_mirror_checks": "'^([0-9a-f]{40}|[0-9a-f]{64})$'",
    # the quantifier of the owner a row of the mirror is bound to and of the owner mapping (ADR-2032 S3b)
    "20261223224127_github_mirror_owner": "'^[a-z0-9][a-z0-9-]{0,38}$'",
    # the quantifiers of the owner, the state and the commit of a pull request's review in the mirror (ADR-2032 S3b)
    "20261223234000_github_mirror_reviews": "'^[A-Z_]{1,32}$'",
    # the closed form of a work VM's ID and the check of the waiting audit rows widened again for the guest's link
    # (ML-06, first part), keeping the launcher's routes
    "20261223113814_guest_link": "'/v1/device/launcher/orders/{id}/result'",
    # the closed forms of an image's commit and digest and the routes of the images in the check of the waiting audit
    # rows (ADR-2020 D-2020-8, ML-05)
    "20261223114500_vm_images": "'/v1/device/image-builds/{id}/report'",
    # the same check widened again for the work start and the report and cancel of a placed test run (ADR-1191 V23, V66)
    "20261226103900_audit_wait_work_start": "'/v1/device/image-builds/{id}/report'",
    # the same check widened again for a device's asks for the answer of a log query (ADR-1191, #3168)
    "20261227081000_audit_wait_loki": "'/v1/device/image-builds/{id}/report'",
    # the same check widened again for a report of the pull request watch (ADR-1191 V17, #3301)
    "20261227153000_audit_wait_pr_watch": "'/v1/device/image-builds/{id}/report'",
    # the closed form of a work VM's or a session VM's ID of the guest's own link (ML-06, second part, #2885)
    "20261226120245_guest_link_session": "'^w?vm-[0-9a-f]{8}$'",
    # later braces no entry listed, so the test failed on develop: the event of a moved target branch named in a comment
    # (ADR-1316 P9b), the quantifiers of the hook ledger and of the redelivery identity (ADR-2032 S1, S1c), routes named
    # in comments, and the JSON of a queue entry named in a comment (#2046)
    "20261221212136_moved_target_event": "`session.target_moved {rule, at}`",
    "20261222182000_github_delivery_ledger": "'^(app|owner):[a-z0-9][a-z0-9/-]{0,79}$'",
    "20261223180000_ci_start": "`POST /v1/device/ci-starts/{start}`",
    "20261223190000_pull_record_agreement": "`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`",
    "20261223202833_github_delivery_redelivery": "'^app:[1-9][0-9]{0,19}$'",
    "20261223230756_session_waiting_ordinary": "`PUT /v1/tasks/{task}/placement`",
    # the routes of a model credential write named in a comment and the empty array default of the raised tasks of the
    # model retry mark (ADR-2431)
    "20261224160512_model_retry_due": "`PUT /v1/device/credentials/{owner}/{kind}`",
    # the empty object a mark of the model retry starts from (ADR-2431)
    "20261227164632_model_retry_kinds": "kinds jsonb NOT NULL DEFAULT '{}'",
    "20261224090004_pull_record_pull_head": "`GET /v1/device/core-reviews/{owner}/{name}/{head}`",
    "20261224090137_subscription_address_head": "`PUT /v1/subscriptions/{id}/addresses`",
    "20261224093002_device_vm_queue_task": '`[{"task_id": <task>}]`',
    # the quantifiers of the release request a device is closed for and of its runner's release commit (#2498)
    "20261224111851_device_release_pause": "'^[0-9a-f]{40}$'",
    # routes named in comments: the write of a topic's list of types (ADR-906 section 2) and the move of a KAS login to
    # its organization (ADR-418)
    "20261223132236_topic_type_list_version": "`PUT /v1/orgs/{org}/topics/{topic}/types`",
    "20261224120548_org_kas": "`POST /v1/orgs/{org}/kas/move`",
    # the list of a person's open deploy requests named in a comment (ADR-849 section 7, #2212)
    "20261221150000_deploy_attention": "`GET /v1/orgs/{org}/deploy-attention`",
    # the list whose pages read the table, named in its comment (ADR-1191, #2843)
    "20261226171500_merge_obligation_open": "`GET /v1/workgroups/{wg}/pr-links?state=obligation`",
    # the route whose pages the two indexes serve, named in their comment (ADR-1191, #2704)
    "20261224191918_event_kind_order": "`GET /v1/scopes/{scope_id}/events`",
    # the check of the waiting audit rows widened again for the routes of a sealed piece (ADR-1191, #2770)
    "20261225094600_audit_wait_pieces": "'/v1/device/contexts/{object}/chunks/{index}'",
    "20261225101500_audit_piece_window": "`PUT /v1/device/contexts/{object}/chunks/{index}`",
    # the quantifiers of the event and the linked commits of a mirrored workflow run and of a branch's newest pushed
    # commit (ADR-1661, #2801)
    "20261226095416_github_mirror_run_origin": "'^[a-z][a-z0-9_]{0,63}$'",
    "20261226095417_core_branch_linear": "'^([0-9a-f]{40}|[0-9a-f]{64})$'",
    # the empty arrays a merge of the packed course rows starts from (ADR-3046, #3046)
    "20261226203500_subscription_course": "at := '{}';",
    # the routes whose totals and pages the indexes serve, named in their comments (ADR-1191, #2850)
    "20261226220602_invite_org_kind_index": "`GET /v1/orgs/{org}/invites`",
    "20261226220603_audit_merge_history": "`GET /v1/orgs/{org}/audit`",
    # the routes of a task's CI runs and of its history, named in the comments of their indexes (ADR-1191)
    "20261227055624_event_ci_runs": "`GET /v1/tasks/{task}/ci-runs`",
    "20261227094623_task_history_indexes": "`GET /v1/tasks/{task}/history`",
    # the route that sets whether the hub leads a workgroup, named in a comment (ADR-3398, #3661)
    "20261228084800_wg_hub_leads": "`PUT /v1/workgroups/{wg}/hub-leads`",
    # the quantifiers of the check of the refused orders of a pull request (#3801)
    "20261228154800_core_pull_order_refused": "'^[0-9a-f]{32}(,[0-9a-f]{32})*$'",
    # the quantifiers of the generation of a handed-over renewal and of the one its confirmation names (ADR-538, #4294,
    # #4309), which no entry listed: the test failed on develop from 20261229075000_renewal_generation on
    "20261229075000_renewal_generation": "'^[0-9a-f]{64}$'",
    "20261229090300_renewal_proof": "'^[0-9a-f]{64}$'",
}
"""Later migrations with a brace the old way read as a placeholder as well, and the text `compose` keeps."""
REFUSED_THE_OLD_WAY = (*QUANTIFIED, *OTHER_BRACES)


def _file(text: str) -> MigrationFile:
    return MigrationFile(version=20990101000000, name="probe", text=text, checksum="0" * 64)


def test_every_migration_composes_and_keeps_the_quantifier(hub_db: HubDatabase) -> None:
    migrations = {item.stem: item for item in load_migrations()}
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for stem in QUANTIFIED:
            text = compose(migrations[stem], hub_db.name, hub_db.writer_role).as_string(owner)
            assert "{0,15}" in text, stem
            assert "{writer}" not in text, stem
            assert "{database}" not in text, stem
        for stem, kept in OTHER_BRACES.items():
            text = compose(migrations[stem], hub_db.name, hub_db.writer_role).as_string(owner)
            assert kept in text, stem
            assert "{writer}" not in text, stem


def test_the_text_is_the_same_as_before_for_every_text_the_old_way_accepted(hub_db: HubDatabase) -> None:
    accepted = 0
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        for item in load_migrations():
            try:
                before = sql.SQL(item.text).format(
                    database=sql.Identifier(hub_db.name), writer=sql.Identifier(hub_db.writer_role)
                )
            except (KeyError, ValueError, IndexError):
                assert item.stem in REFUSED_THE_OLD_WAY
                continue
            accepted += 1
            assert compose(item, hub_db.name, hub_db.writer_role).as_string(owner) == before.as_string(owner), item.stem
    assert accepted > 100


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("GRANT SELECT ON t TO {writer};", 'GRANT SELECT ON t TO "w";'),
        ("COMMENT ON DATABASE {database} IS 'x';", "COMMENT ON DATABASE \"d\" IS 'x';"),
        ("SELECT '{{}}', '{{writer}}';", "SELECT '{}', '{writer}';"),
        ("CHECK (v ~ '^[A-Z]{0,15}$')", "CHECK (v ~ '^[A-Z]{0,15}$')"),
        ("SELECT '{1}', '{x}', '}', '{';", "SELECT '{1}', '{x}', '}', '{';"),
    ],
)
def test_only_the_two_placeholders_and_doubled_braces_change(hub_db: HubDatabase, text: str, expected: str) -> None:
    with hub_db.connect(hub_db.owner_role, autocommit=True) as owner:
        assert compose(_file(text), "d", "w").as_string(owner) == expected


def test_a_fresh_database_migrates(hub_db: HubDatabase) -> None:
    count = len(load_migrations())
    assert run_migrate(hub_db.migrate_env()) == (f"applied {count}", 0)
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {count}", 0)
