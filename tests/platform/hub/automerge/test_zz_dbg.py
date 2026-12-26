from tests.platform.hub.automerge.test_hubfacts_requests import *
from tests.platform.hub.automerge.test_hubfacts_requests import stored
def test_x(stored):
    stored.deliver(("workflow_run", FLOWED), ("check_run", DONE))
    stored.stored("success", {"success": 1})
    d=stored.desk
    print(d.rows("SELECT owner, repository_id, head_sha, status FROM hub.gh_check_run"), d.rows("SELECT * FROM hub.gh_position"), stored.context.clock())
    print(d.rows("SELECT r.reader,r.read_error,r.reconciled_at,r.github_id,p.draft,p.state,p.ci,p.ci_counts FROM hub.core_pull p JOIN hub.core_repo r ON r.id=p.repo_id"))
    with d.hub.pool.connection() as c: print(ci.head_checks(c, 7, "dfxswiss", HEAD, stored.context.clock(), enabled=True))
    print(d.rows('SELECT kind,cause,detail,repository_id,head_sha FROM hub.gh_sync_reason'))
    assert 0
