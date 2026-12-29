"""The release automation `.github/workflows/auto-release-pr.yaml` opens the release pull request within seconds of a
merge (owner, 2026-12-11): its one step is run here for real - the treeless fetch against a local origin that stands in
for GitHub (`url.<origin>.insteadOf`), the ancestry script of the pushed commit and a fake `gh` that keeps the open pull
requests - in each case of a fresh repository."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import dispatch_status

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "auto-release-pr.yaml"
SCRIPT = ROOT / "scripts" / "release-ancestry.sh"
REPO = "DFXswiss/agent"
STEP = "Open the missing release pull requests"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

FAKE_GH = r"""#!/usr/bin/env bash
# The part of the gh CLI the step uses: `pr list --base B --head H ... --jq ...` answers the number of open release pull
# requests of the pair, `pr create ... --base B --head H ...` records the call, opens one and prints its address with
# the next number, and records a pair opened as a draft in `drafts`; FAKE_CREATE=race opens it and fails (a parallel
# run was first), FAKE_CREATE=fail only fails, FAKE_CREATE=nonumber
# prints an address without a number. `workflow run ...` records the dispatch with its arguments; FAKE_DISPATCH=fail
# fails it, FAKE_DISPATCH=<file> only the dispatch of that workflow.
set -euo pipefail
cmd="$1 $2"; shift 2
if [ "$cmd" = "workflow run" ]; then
  echo "$*" >> "$FAKE_STATE/dispatched"
  case "${FAKE_DISPATCH:-ok}" in
    fail | "$1") echo "HTTP 403: Resource not accessible by integration" >&2; exit 1 ;;
  esac
  exit 0
fi
base=""; head=""; draft=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --draft) draft=yes; shift ;;
    --base) base="$2"; shift 2 ;;
    --head) head="$2"; shift 2 ;;
    *) shift ;;
  esac
done
open="$FAKE_STATE/open-$head-$base"
case "$cmd" in
  "pr list") if [ -f "$open" ]; then echo 1; else echo 0; fi ;;
  "pr create")
    echo "$head->$base" >> "$FAKE_STATE/created"
    if [ -n "$draft" ]; then echo "$head->$base" >> "$FAKE_STATE/drafts"; fi
    number=$(( $(wc -l < "$FAKE_STATE/created") + 40 ))
    case "${FAKE_CREATE:-ok}" in
      ok) touch "$open"; echo "https://github.com/x/y/pull/$number" ;;
      nonumber) touch "$open"; echo "https://github.com/x/y/pull/" ;;
      race) touch "$open"; echo "a pull request for $head into $base already exists" >&2; exit 1 ;;
      *) echo "GraphQL: something failed" >&2; exit 1 ;;
    esac ;;
  *) echo "fake gh: unexpected $cmd" >&2; exit 2 ;;
esac
"""


def workflow() -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return data


def job() -> dict[str, Any]:
    result: dict[str, Any] = workflow()["jobs"]["create-release-pr"]
    return result


def step() -> dict[str, Any]:
    steps: list[dict[str, Any]] = job()["steps"]
    (found,) = [s for s in steps if s.get("name") == STEP]
    return found


def git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False, env=env)
    assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
    return done.stdout.strip()


class Origin:
    """A bare repository that stands in for GitHub, built from a work tree with the release branches."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.work = tmp / "work"
        self.bare = tmp / "origin.git"
        self.work.mkdir()
        git(self.work, "init", "-q", "-b", "main")
        git(self.work, "config", "user.email", "t@example.invalid")
        git(self.work, "config", "user.name", "t")
        (self.work / "scripts").mkdir()
        shutil.copy(SCRIPT, self.work / "scripts" / "release-ancestry.sh")
        self.commit("A")

    def commit(self, name: str) -> str:
        (self.work / f"{name}.txt").write_text(name, encoding="utf-8")
        git(self.work, "add", "-A")
        git(self.work, "commit", "-q", "-m", name)
        return git(self.work, "rev-parse", "HEAD")

    def branch(self, name: str, start: str = "HEAD") -> None:
        git(self.work, "switch", "-q", "-C", name, start)

    def publish(self) -> None:
        if self.bare.exists():
            shutil.rmtree(self.bare)
        git(self.tmp, "clone", "-q", "--bare", "--no-local", str(self.work), str(self.bare))
        # what GitHub serves: partial clones and the objects of a reachable commit on demand
        git(self.bare, "config", "uploadpack.allowFilter", "true")
        git(self.bare, "config", "uploadpack.allowAnySHA1InWant", "true")

    def tip(self, name: str) -> str:
        return git(self.work, "rev-parse", name)


def released(tmp: Path) -> Origin:
    """main A, staging A-B, develop A-B-C: both pairs have commits to release and one merge base each."""
    origin = Origin(tmp)
    origin.branch("staging")
    origin.commit("B")
    origin.branch("develop")
    origin.commit("C")
    return origin


def run(
    tmp: Path, origin: Origin, sha: str, *, create: str = "ok", opened: tuple[str, ...] = (), dispatch: str = "ok"
) -> tuple[int, str, Path]:
    """Run the step as the runner does (`bash -e -o pipefail`, the step's env) in an empty work directory."""
    origin.publish()
    state = tmp / "state"
    state.mkdir(exist_ok=True)
    for pair in opened:
        (state / f"open-{pair}").touch()
    tools = tmp / "bin"
    tools.mkdir(exist_ok=True)
    gh = tools / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)
    config = tmp / "gitconfig"
    config.write_text(
        f'[url "file://{origin.bare}"]\n\tinsteadOf = https://github.com/{REPO}.git\n'
        '[protocol "file"]\n\tallow = always\n',
        encoding="utf-8",
    )
    runner_temp = tmp / "runner-temp"
    runner_temp.mkdir(exist_ok=True)
    workspace = tmp / "workspace"
    if workspace.exists():
        shutil.rmtree(workspace)
    workspace.mkdir()
    script = tmp / "step.sh"
    script.write_text(step()["run"], encoding="utf-8")
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp),
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "PAIRS": job()["env"]["PAIRS"],
        "GH_TOKEN": "token",
        "REPO": REPO,
        "SHA": sha,
        "RUNNER_TEMP": str(runner_temp),
        "FAKE_STATE": str(state),
        "FAKE_CREATE": create,
        "FAKE_DISPATCH": dispatch,
    }
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", str(script)],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    return done.returncode, done.stdout + done.stderr, state


def created(state: Path) -> list[str]:
    path = state / "created"
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def dispatched(state: Path) -> list[str]:
    path = state / "dispatched"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


SOURCE = "platform-release-source.yml"
GATE = "platform-release-gate.yml"


def into_main(number: int) -> list[str]:
    """What the run dispatches for the release pull request staging -> main it opened: the release source check and the
    release gate, whose status holds the merge."""
    return [f"{workflow} --ref staging -f pr={number}" for workflow in (SOURCE, GATE)]


def test_the_job_needs_no_checkout_and_each_branch_has_its_own_group() -> None:
    """No action and no checkout of the files: the step fetches the commit graph itself. One group per branch, the run
    in progress never cancelled; the step's env carries the facts the script reads (no expression inside it)."""
    data = workflow()
    assert data["concurrency"] == {"group": "auto-release-pr-${{ github.ref }}", "cancel-in-progress": False}
    assert [s.get("name") for s in job()["steps"]] == [STEP, dispatch_status.DEVELOP_OPEN_STEP]
    assert all("uses" not in s for s in job()["steps"])
    assert job()["runs-on"] == "ubuntu-latest"
    assert step()["env"] == {
        "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}",
        "REPO": "${{ github.repository }}",
        "SHA": "${{ github.sha }}",
    }
    run_text: str = step()["run"]
    assert "${{" not in run_text
    assert "--filter=tree:0" in run_text
    assert "fetch-depth" not in WORKFLOW.read_text(encoding="utf-8")


def test_it_opens_both_missing_release_pull_requests_from_the_commit_graph_only(tmp_path: Path) -> None:
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("develop"))
    assert code == 0, out
    assert created(state) == ["develop->staging", "staging->main"]
    # each opened pull request gets its release source check on its head branch at once (ADR-943, addendum), and the one
    # into main its release gate, so no person has to approve the run GitHub holds (ADR-1821)
    assert dispatched(state) == [f"{SOURCE} --ref develop -f pr=41", *into_main(42)]
    # the one approval of a release merges it, and GitHub merges no draft
    assert (state / "drafts").read_text(encoding="utf-8").split() == ["develop->staging"]
    assert "develop -> staging: opened https://github.com/x/y/pull/41" in out
    # treeless: the fetch brought commits only, the trees of the tips are still missing in the work directory
    missing = git(tmp_path / "workspace", "rev-list", "--objects", "--missing=print", "origin/main")
    assert any(line.startswith("?") for line in missing.splitlines()), missing


def test_an_open_release_pull_request_is_kept(tmp_path: Path) -> None:
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("staging"), opened=("develop-staging",))
    assert code == 0, out
    assert "develop -> staging: the release pull request is open" in out
    assert created(state) == ["staging->main"]
    # the open one got its check when it was opened, and its newer commits start their own runs
    assert dispatched(state) == into_main(41)


def test_nothing_to_release_and_a_missing_branch_open_nothing(tmp_path: Path) -> None:
    origin = Origin(tmp_path)
    origin.branch("staging")
    code, out, state = run(tmp_path, origin, origin.tip("staging"))
    assert code == 0, out
    assert "develop -> staging: a branch of the pair is missing" in out
    assert "staging -> main: nothing to release" in out
    assert created(state) == []


def test_a_parallel_run_that_opened_it_first_is_no_failure(tmp_path: Path) -> None:
    """The runs of develop and staging decide at the same time in their own groups: GitHub refuses the second
    `gh pr create` of a pair, and the run passes when the pull request is open."""
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("develop"), create="race")
    assert code == 0, out
    assert "develop -> staging: the release pull request is open (opened by a parallel run)" in out
    assert "staging -> main: the release pull request is open (opened by a parallel run)" in out
    assert created(state) == ["develop->staging", "staging->main"]
    # the run that opened it dispatches its check
    assert dispatched(state) == []


def test_a_failed_create_fails_the_run_after_the_other_pair(tmp_path: Path) -> None:
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("develop"), create="fail")
    assert code == 1, out
    assert "::error::develop -> staging: the release pull request could not be opened" in out
    assert created(state) == ["develop->staging", "staging->main"]
    assert "::error::The release step failed for: develop->staging staging->main" in out
    assert dispatched(state) == []


def test_a_failed_dispatch_fails_the_run_after_the_other_pair(tmp_path: Path) -> None:
    """The release pull request is open, but without its check: the run fails, names how to start it by hand, and
    still opens and checks the other pair."""
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("develop"), dispatch="fail")
    assert code == 1, out
    assert created(state) == ["develop->staging", "staging->main"]
    assert dispatched(state) == [f"{SOURCE} --ref develop -f pr=41", *into_main(42)]
    assert "::error::develop -> staging: the release source check of #41 could not be started" in out
    assert "Run workflow on develop with pr 41" in out
    # both checks of staging -> main failed to start, and the pair is named once
    assert "::error::The release step failed for: develop->staging staging->main (see above)" in out


def test_a_failed_dispatch_of_the_release_gate_alone_fails_the_run(tmp_path: Path) -> None:
    """Without its run the status `release gate` is missing, which holds the release: the run names the start by
    hand."""
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("develop"), dispatch=GATE)
    assert code == 1, out
    assert dispatched(state) == [f"{SOURCE} --ref develop -f pr=41", *into_main(42)]
    assert "::error::staging -> main: the release gate of #42 could not be started" in out
    assert "Actions -> release gate -> Run workflow on staging with pr 42" in out
    assert "::error::The release step failed for: staging->main (see above)" in out


def test_an_address_without_a_number_dispatches_nothing_and_fails_the_run(tmp_path: Path) -> None:
    origin = released(tmp_path)
    code, out, state = run(tmp_path, origin, origin.tip("develop"), create="nonumber")
    assert code == 1, out
    assert dispatched(state) == []
    assert "::error::develop -> staging: no pull request number in 'https://github.com/x/y/pull/'" in out
    assert "::error::The release step failed for: develop->staging staging->main" in out


def test_a_failed_ancestry_check_opens_nothing_for_its_pair_and_fails_the_run(tmp_path: Path) -> None:
    """A commit made directly on main breaks rule 2 for staging -> main; develop -> staging still opens."""
    origin = released(tmp_path)
    origin.branch("main", "main")
    origin.commit("hotfix")
    code, out, state = run(tmp_path, origin, origin.tip("develop"))
    assert code == 1, out
    assert created(state) == ["develop->staging"]
    assert dispatched(state) == [f"{SOURCE} --ref develop -f pr=41"]
    assert "::error::staging -> main: the ancestry check failed" in out
    assert "::error::The release step failed for: staging->main" in out


def test_the_ancestry_script_comes_from_the_pushed_commit(tmp_path: Path) -> None:
    """As the checkout of the pushed commit before: a dispatch of another branch runs that branch's script."""
    origin = released(tmp_path)
    origin.branch("feature", "develop")
    (origin.work / "scripts" / "release-ancestry.sh").write_text('echo "feature script $1"\n', encoding="utf-8")
    sha = origin.commit("feature")
    code, out, state = run(tmp_path, origin, sha)
    assert code == 0, out
    assert "feature script staging" in out
    assert "feature script main" in out
    assert created(state) == ["develop->staging", "staging->main"]


# --- the light checks of a head of develop, open until their run ended (ADR-957, addendum) ----------------------------

STATUS_GH = """#!/usr/bin/env python3
# `gh api` as the step uses it, on the statuses of each commit in FAKE_STATE ({sha: [status, newest first]}). FAKE_RACE
# names the call after which the light run posts `success`: `read` or `post`, the first one, or `third read`, the one
# right before the step posts on a commit without a status. FAKE_FAIL fails every
# `read`, `post` or `tip`; with `lost` GitHub stores the second post, the light run posts `success` of its next run
# before it, and the answer to the post is lost. `going` lists for each commit the
# answers to the questions for its run of platform-pr-check, of which the last one stays; FAKE_FAIL `runs` fails them.
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
path = Path(os.environ["FAKE_STATE"])
state = json.loads(path.read_text())
target = next(a for a in args if a.startswith("repos/"))
kind = "tip" if "/git/ref/" in target else "runs" if "/actions/" in target else "post" if "POST" in args else "read"
if kind == os.environ["FAKE_FAIL"]:
    sys.exit(1)
if kind == "tip":
    print(state["tip"])
    sys.exit(0)
if kind == "runs":
    assert "/platform-pr-check.yml/runs?branch=develop&head_sha=" in target
    answers = state["going"].get(target.partition("head_sha=")[2]) or [""]
    print(answers.pop(0) if len(answers) > 1 else answers[0])
    path.write_text(json.dumps(state))
    sys.exit(0)
sha = target.split("/")[4]
own = state["statuses"].setdefault(sha, [])


def add(values):
    state["next"] += 1
    own.insert(0, [state["next"], *values])


if kind == "post":
    fields = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("repos/"))
    assert fields["context"] == os.environ["CONTEXT"]
    state["posts"] += 1
    lost = os.environ["FAKE_FAIL"] == "lost" and state["posts"] == 2
    if lost:
        add(["success", "passed", "https://github.com/runs/3"])
    add([fields["state"], fields["description"], fields["target_url"]])
    if lost:
        path.write_text(json.dumps(state))
        sys.exit(1)
else:
    for one in own:
        print(*one[1:], sep="\\t")
state["reads"] += kind == "read"
moments = [kind, "third read"] if (kind, state["reads"]) == ("read", 3) else [kind]
if os.environ["FAKE_RACE"] in moments and not state["raced"]:
    state["raced"] = True
    add(["success", "passed", "https://github.com/runs/2"])
path.write_text(json.dumps(state))
"""
HEAD = "a" * 40


def open_step() -> dict[str, Any]:
    found: dict[str, Any] = job()["steps"][-1]
    return found


TIP = "b" * 40
RUNNING = ["pending", "running", "https://github.com/runs/1"]
PASSED = ["success", "passed", "https://github.com/runs/2"]
PAGE = f"https://github.com/{REPO}/actions/workflows/platform-pr-check.yml"
OPEN = ["pending", "no run of platform-pr-check for this commit goes or has finished", PAGE]


def again(status: list[str]) -> list[str]:
    """A light run's status as the step posts it again."""
    return [*status[:2], f"{status[2]}#shown-again"]


def run_open(
    tmp: Path,
    known: dict[str, list[list[str]]] | None = None,
    *,
    going: dict[str, list[str]] | None = None,
    **fake: str,
) -> tuple[int, dict[str, list[list[str]]], list[str], str]:
    """The step under bash with a fake `gh` and `sleep`, with the statuses `known` per commit, newest first: its exit
    code, the statuses after it, the `gh` calls and the output."""
    for name, text in (("gh", STATUS_GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (tmp / name).write_text(text, encoding="utf-8")
        (tmp / name).chmod(0o755)
    statuses = {sha: [[n, *one] for n, one in enumerate(found, start=1)] for sha, found in (known or {}).items()}
    state = {
        "tip": fake.get("tip", HEAD),
        "going": going or {},
        "next": 100,
        "posts": 0,
        "reads": 0,
        "raced": False,
        "statuses": statuses,
    }
    (tmp / "state").write_text(json.dumps(state), encoding="utf-8")
    env = {
        "PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}",
        "REPO": REPO,
        "SHA": HEAD,
        "CONTEXT": open_step()["env"]["CONTEXT"],
        "GITHUB_SERVER_URL": "https://github.com",
        "FAKE_LOG": str(tmp / "log"),
        "FAKE_STATE": str(tmp / "state"),
        "FAKE_RACE": fake.get("race", ""),
        "FAKE_FAIL": fake.get("fail", ""),
    }
    done = subprocess.run(
        ["bash", "-e", "-c", open_step()["run"]], env=env, capture_output=True, text=True, check=False, timeout=60
    )
    after = json.loads((tmp / "state").read_text(encoding="utf-8"))["statuses"]
    calls = (tmp / "log").read_text(encoding="utf-8").splitlines()
    return done.returncode, {k: [one[1:] for one in v] for k, v in after.items()}, calls, done.stdout + done.stderr


def test_a_pushed_head_of_develop_shows_its_light_checks_as_open() -> None:
    """After the release pull requests and also when that step failed, on develop alone; its values come through env."""
    step_ = open_step()
    assert step_["name"] == dispatch_status.DEVELOP_OPEN_STEP
    assert step_["if"] == "always() && github.ref == 'refs/heads/develop'"
    assert step_["env"] == {
        "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}",
        "REPO": "${{ github.repository }}",
        "SHA": "${{ github.sha }}",
        "CONTEXT": dispatch_status.DEVELOP_CONTEXT,
    }
    assert "${{" not in step_["run"]


def test_the_open_status_is_posted_once_and_never_over_a_light_run(tmp_path: Path) -> None:
    """A status that is there stays, whatever number of older ones is below it: every page is read."""
    code, after, calls, out = run_open(tmp_path)
    assert (code, after) == (0, {HEAD: [OPEN]}), out
    assert all("--paginate" in call for call in calls if "/commits/" in call)
    for found in ([OPEN], [PASSED, OPEN], [RUNNING, PASSED, OPEN], [PASSED] + [RUNNING] * 150):
        code, after, calls, out = run_open(tmp_path, {HEAD: found})
        assert (code, after) == (0, {HEAD: found}), out


def test_a_run_that_goes_is_never_shown_as_waiting(tmp_path: Path) -> None:
    """ADR-3794: it shows as a check run in progress by itself, and GitHub draws every `pending` as waiting."""
    code, after, calls, out = run_open(tmp_path, tip=TIP, going={HEAD: ["goes"], TIP: ["goes"]})
    assert (code, after) == (0, {HEAD: [], TIP: []}), out
    assert not [call for call in calls if "POST" in call]
    # a question GitHub does not answer never hides that nothing has finished
    code, after, _calls, out = run_open(tmp_path, going={HEAD: ["goes"]}, fail="runs")
    assert (code, after) == (0, {HEAD: [OPEN]}), out


def test_a_run_that_only_waits_for_its_start_shows_as_waiting(tmp_path: Path) -> None:
    """Red before: a queued run counted as one that goes, so one cancelled before its start left no status at all. The
    step waits for the start first, since the run of a push starts within seconds as a rule."""
    code, after, calls, out = run_open(tmp_path, going={HEAD: ["queued"] * 10 + ["goes"]})
    assert (code, after) == (0, {HEAD: []}), out
    code, after, calls, out = run_open(tmp_path, going={HEAD: ["queued"]})
    assert (code, after) == (0, {HEAD: [OPEN]}), out
    # cancelled while it waited
    code, after, calls, out = run_open(tmp_path, going={HEAD: ["queued", "queued", ""]})
    assert (code, after) == (0, {HEAD: [OPEN]}), out
    assert len([call for call in calls if "POST" in call]) == 2  # one of each of the two last runs
    # a result that comes while the step waits stays alone
    code, after, calls, out = run_open(tmp_path, going={HEAD: ["queued"]}, race="third read")
    assert (code, after) == (0, {HEAD: [PASSED]}), out


@pytest.mark.parametrize(
    ("runs", "said"),
    [([], ""), (["completed"], ""), (["queued", "completed"], "queued"), (["completed", "in_progress"], "goes")],
)
def test_the_state_of_the_runs_is_read_from_github_s_answer(runs: list[str], said: str) -> None:
    query = re.search(r"head_sha=\$1\" --jq '(.*?)'", open_step()["run"], re.DOTALL)
    assert query
    answer = json.dumps({"workflow_runs": [{"status": status} for status in runs]})
    done = subprocess.run(["jq", "-r", query.group(1)], input=answer, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == said


@pytest.mark.parametrize("race", ["read", "third read", "post"])
@pytest.mark.parametrize("before", [[], [OPEN]], ids=["none", "open"])
def test_a_result_that_comes_while_the_step_works_stays_on_top(
    tmp_path: Path, race: str, before: list[list[str]]
) -> None:
    """Red before: a result between the read and the post stood below `pending` for good."""
    code, after, _calls, out = run_open(tmp_path, {HEAD: before}, race=race)
    assert code == 0, out
    if before and race != "read":  # nothing is posted over the open status, so the light run posts after the step
        assert after == {HEAD: before}
    else:
        assert after[HEAD][0] in (PASSED, again(PASSED))


def test_a_repeated_status_whose_answer_was_lost_covers_no_newer_result(tmp_path: Path) -> None:
    """Red before: GitHub stored the repeated status of run 2 above the result of run 3, its answer was lost, and the
    step took its own post for the newest run."""
    newest = ["success", "passed", "https://github.com/runs/3"]
    code, after, _calls, out = run_open(tmp_path, race="third read", fail="lost")
    assert code == 0, out
    assert after == {HEAD: [again(newest), again(PASSED), newest, OPEN, PASSED]}
    # a later run of the step leaves it as it is
    code, later, _calls, out = run_open(tmp_path, {HEAD: after[HEAD]})
    assert (code, later) == (0, after), out


def test_a_run_for_an_older_commit_opens_the_tip_of_develop_as_well(tmp_path: Path) -> None:
    """Red before: a re-run for an older commit replaced the waiting run of the tip, and nothing opened the tip."""
    code, after, _calls, out = run_open(tmp_path, {HEAD: [PASSED, OPEN]}, tip=TIP)
    assert (code, after) == (0, {HEAD: [PASSED, OPEN], TIP: [OPEN]}), out
    code, after, _calls, out = run_open(tmp_path, {HEAD: [PASSED], TIP: [RUNNING]}, tip=TIP)
    assert (code, after) == (0, {HEAD: [PASSED], TIP: [RUNNING]}), out


@pytest.mark.parametrize("fail", ["read", "post", "tip"])
def test_an_open_status_that_is_not_confirmed_fails_the_run(tmp_path: Path, fail: str) -> None:
    code, _after, _calls, out = run_open(tmp_path, fail=fail)
    assert code == 1
    text = "the tip of develop was not read" if fail == "tip" else f"was not confirmed on {HEAD}"
    assert text in out
