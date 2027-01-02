"""U-HUB-models (ADR-1027, rule E-76): what the hub decides for a session of the second and the third agent program,
and how it reaches the runner and the guest.

- the tables of `agent_hub.agents.programs`: the models of each further program's family (the pin's and the task
  model's check, `combinations.model_allowed`) and the tool lists of each further program;
- the chain hub -> runner -> guest for both families, with a model and without one (the program's own default): the
  device state's `program`, the runner's reading of it (no catalog of the first program, no choice of its own), the
  relay form's allow-list and the guest gateway's check of a model against it, and the tool lists of the guest's start;
- what the third program does not run yet (ADR-1027 section 13): a subagent (`subagent.request` rejected), a session
  with a rights profile and a re-placement that would restore a checkpoint - refused by the hub with
  `combination_unavailable` and a named detail before any device is asked; the second program runs them all (the
  owner's decision of 2026-12-14).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest.gateway_credentials import parse_credential
from agent_guest.relay_grant import Grant, credential_body
from agent_hub.agents import combinations, programs, relay, retirement
from agent_hub.agents.combinations import ALLOWED, CLAUDE_CODE, PROGRAM_FAMILIES, PROGRAMS, Combination
from agent_hub.config import CatalogInvalid, parse_model_catalog
from agent_hub.errors import HubError
from agent_hub.models import allowed
from agent_hub.operations import register
from agent_runner.model import ordered, orders
from agent_runner.model import relay as runner_relay
from agent_runner.sessions import desired as runner_desired
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import CATALOG, T0, _decide, _settings
from tests.platform.hub.models.test_pinned import (
    CODEX_KEY,
    CODEX_LOGIN,
    _desk,
    _obeying,
    _order,
    _platform,
    _pooled,
    _put,
    _record,
    _relay_ready,
)

GOOGLE_KEY = {"agent_program": "antigravity-cli", "provider_family": "google", "access_kind": "api_key"}
FIRST_MODEL = CATALOG["access"]["api_key"]["allowed"][0]
PARSED = parse_model_catalog(CATALOG)
RELEASED_CATALOG = Path(__file__).resolve().parents[4] / "contracts" / "model-catalog.example.json"
"""The catalog the release ships as the hub's (`docs/platform/runbooks/model-removal.md`)."""


@pytest.fixture(autouse=True)
def day(monkeypatch: pytest.MonkeyPatch) -> None:
    """A day on which one access of the second program refused `gpt-5.2-codex` and the other still ran it: the rule per
    access kind; what holds once a model ended for both is `test_retired.py`."""
    monkeypatch.setattr(retirement, "today", lambda: "2026-06-01")


def test_one_table_per_family_and_per_program() -> None:
    assert set(programs.FAMILY_MODELS) == set(PROGRAM_FAMILIES)
    assert set(programs.PROGRAM_TOOLS) == set(PROGRAMS) - {CLAUDE_CODE}
    google = [item.model_id for item in programs.FAMILY_MODELS["google"]]
    assert "gemini-4-neon-medium" in google  # the third program's own default is one of the list (ADR-1027 12 e)
    tools = programs.PROGRAM_TOOLS["antigravity-cli"]
    assert set(tools.permitted_kinds) == {"read", "search", "think", "edit"}
    assert {"run_command", "search_web", "read_url_content", "invoke_subagent"} <= set(tools.disabled_tools)
    assert programs.PROGRAM_TOOLS["codex-app-server"] == programs.Tools((), (), compacts_at_limit=True)
    assert not tools.compacts_at_limit  # no setting that works at the pinned version (ADR-5798)
    assert programs.further("antigravity-cli") is tools
    assert programs.further(CLAUDE_CODE) is programs.further(None) is None
    assert (programs.OPENAI, programs.GOOGLE) == (combinations.OPENAI, combinations.GOOGLE)
    assert (programs.CODEX_APP_SERVER, programs.ANTIGRAVITY_CLI) == (combinations.CODEX, combinations.ANTIGRAVITY)


def test_a_relayed_family_takes_a_model_of_its_table_only(keys: Keys) -> None:
    catalog = keys.hub.config.model_catalog
    codex = Combination("codex-app-server", "openai", "api_key")
    agy = Combination("antigravity-cli", "google", "api_key")
    assert combinations.model_allowed(catalog, codex, "gpt-5.2-codex")
    assert combinations.model_allowed(catalog, agy, "gemini-4-neon-high")
    assert combinations.model_allowed(catalog, agy, None)
    assert not combinations.model_allowed(catalog, agy, "gpt-5.2-codex")  # the other family's model
    assert not combinations.model_allowed(catalog, codex, FIRST_MODEL)  # a model of the first program
    assert not combinations.model_allowed(catalog, ALLOWED[0], "gemini-4-neon-high")
    allowed.check_task(catalog, "gemini-4-neon-high")  # a task's model may be a family model ...
    with pytest.raises(HubError):
        allowed.check(catalog, "gemini-4-neon-high")  # ... the owner's default never
    with pytest.raises(HubError):
        allowed.check_task(catalog, "no-such-model")


def test_every_named_family_default_is_on_the_familys_list() -> None:
    assert set(programs.FAMILY_DEFAULTS) == set(programs.FAMILY_MODELS)
    for family, default in programs.FAMILY_DEFAULTS.items():
        assert default is None or programs.allows(family, default)
    assert programs.FAMILY_DEFAULTS["openai"] == "gpt-6.2-sol"  # the second program never runs its own default


def test_every_family_default_runs_on_every_access_kind_of_its_family() -> None:
    """The one rule of a default for both programs (ADR-1027 amendment of 2026-12-28): the first program's defaults
    must be allowed for both of its kinds (`agent_hub.config._first_program_defaults`), and so must a further family's
    named default - a default one of its kinds refuses is the bug of 2026-12-28, in which every session of the second
    program on a subscription login was bound to a model that login cannot run and failed at its start."""
    for family in programs.FAMILY_MODELS:
        kinds = frozenset(row.kind for row in ALLOWED if row.family == family)
        assert kinds, family
        assert programs.default_runs_everywhere(family, kinds), family
        default = programs.FAMILY_DEFAULTS[family]
        for row in (row for row in ALLOWED if row.family == family):
            assert combinations.model_allowed(PARSED, row, default), (row, default)


def test_a_default_one_access_kind_refuses_fails_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """The check above fails for the former default, which the provider refuses on a subscription login - and the hub
    refuses to start with it, as with a first-program default its catalog does not allow on both kinds."""
    released = json.loads(RELEASED_CATALOG.read_text(encoding="utf-8"))
    parse_model_catalog(released)  # the defaults of both programs keep the rule
    # the first program's platform default, which the release ships as the hub's catalog
    assert released["first_program_defaults"]["opus"] == "claude-opus-5-6"
    first = json.loads(json.dumps(released))
    first["access"]["subscription"]["allowed"].remove("claude-opus-5-6")
    with pytest.raises(CatalogInvalid, match=r"first_program_defaults\.opus"):
        parse_model_catalog(first)
    monkeypatch.setitem(programs.FAMILY_DEFAULTS, "openai", "gpt-5.2-codex")
    assert not programs.default_runs_everywhere("openai", frozenset({"subscription", "api_key"}))
    assert programs.default_runs_everywhere("openai", frozenset({"api_key"}))
    with pytest.raises(CatalogInvalid, match="the default of the family openai"):
        parse_model_catalog(released)


def test_a_model_an_access_kind_refuses_is_no_model_of_that_kind() -> None:
    """`gpt-5.2-codex` runs on an API key only: a subscription task may not name it, no session on a subscription is
    bound to it, and the allow-list of such a session leaves it out - as a catalog model outside a kind's `allowed`
    list for the first program. `gpt-6.3-astra` stays a model of both kinds."""
    login = Combination("codex-app-server", "openai", "subscription")
    key = Combination("codex-app-server", "openai", "api_key")
    assert not combinations.model_allowed(PARSED, login, "gpt-5.2-codex")
    assert combinations.model_allowed(PARSED, key, "gpt-5.2-codex")
    for model in ("gpt-6.2-sol", "gpt-6.3-astra"):
        assert combinations.model_allowed(PARSED, login, model)
        assert combinations.model_allowed(PARSED, key, model)
    assert programs.session_model("openai", "gpt-5.2-codex", kind="subscription") == "gpt-6.2-sol"
    assert programs.session_model("openai", "gpt-5.2-codex", "gpt-6.3-astra", kind="subscription") == "gpt-6.3-astra"
    assert programs.session_model("openai", "gpt-5.2-codex", kind="api_key") == "gpt-5.2-codex"
    on_login = programs.state_entry("codex-app-server", "openai", "gpt-5.2-codex", kind="subscription")
    assert on_login["model_id"] == "gpt-6.2-sol"
    assert [item["model_id"] for item in on_login["models_allowed"]] == ["gpt-6.2-sol", "gpt-6.3-astra"]
    on_key = programs.state_entry("codex-app-server", "openai", None, kind="api_key")
    assert [item["model_id"] for item in on_key["models_allowed"]] == ["gpt-6.2-sol", "gpt-6.3-astra", "gpt-5.2-codex"]


def test_the_state_entry_names_a_model_of_the_family_or_its_default() -> None:
    entry = programs.state_entry("antigravity-cli", "google", "gemini-4-neon-high")
    assert entry["model_id"] == "gemini-4-neon-high"
    assert programs.state_entry("antigravity-cli", "google", "gpt-5.2-codex")["model_id"] is None
    assert programs.state_entry("antigravity-cli", "google", None)["model_id"] is None
    # the second program: a task without a model, or with another family's, runs the family's named default
    assert programs.state_entry("codex-app-server", "openai", None)["model_id"] == "gpt-6.2-sol"
    assert programs.state_entry("codex-app-server", "openai", "gemini-4-neon-high")["model_id"] == "gpt-6.2-sol"
    assert programs.state_entry("codex-app-server", "openai", "gpt-5.2-codex")["model_id"] == "gpt-5.2-codex"
    assert programs.session_model("openai", None) == "gpt-6.2-sol"
    assert programs.session_model("google", None) is None
    assert programs.session_model("no-such-family", None) is None
    # of several named models the first one of the family's list: the request, the setting for subagents, the task
    assert programs.session_model("openai", "gpt-6.3-astra", None, "gpt-5.2-codex") == "gpt-6.3-astra"
    assert programs.session_model("openai", None, "claude-sonnet-5-5", "gpt-6.3-astra") == "gpt-6.3-astra"
    tools = programs.PROGRAM_TOOLS["antigravity-cli"]
    assert entry["permitted_kinds"] == list(tools.permitted_kinds)
    assert entry["disabled_tools"] == list(tools.disabled_tools)
    assert "run_command" in entry["disabled_tools"]
    assert programs.state_tools("antigravity-cli") == {
        "permitted_kinds": list(tools.permitted_kinds),
        "disabled_tools": list(tools.disabled_tools),
    }


@pytest.mark.parametrize(
    ("combination", "family", "model"),
    [
        (CODEX_KEY, "openai", None),
        (CODEX_KEY, "openai", "gpt-5.2-codex"),
        (GOOGLE_KEY, "google", None),
        (GOOGLE_KEY, "google", "gemini-4-neon-high"),
    ],
    ids=["second-default", "second-model", "third-default", "third-model"],
)
def test_the_chain_from_the_hub_to_the_guest_carries_the_hubs_model_list_and_tools(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, combination: dict[str, str], family: str, model: str | None
) -> None:
    desk = _desk(keys)
    _pooled(keys)  # a Claude record of the organization and DFX access would serve an unpinned task
    _settings(keys, "auto", FIRST_MODEL)  # the owner's default of the first program never reaches such a session
    assert _put(keys, combination).status_code == 200
    program = combination["agent_program"]
    if family == "openai":
        # the second program's family runs on the owner's own record under `CK` (owner decision of 2026-12-14)
        _record(keys, keys.bill.scene.writer.id, "openai_api_key")
    _relay_ready(keys, monkeypatch, combinations.RUNTIME_FEATURES[program], relay.RUNNER_FEATURE)
    _platform(monkeypatch)
    task, session = desk.started()
    if model is not None:
        keys.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", model, task)
    # the hub
    [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
    assert entry["program"] == programs.state_entry(program, family, model, kind="api_key")
    runs = programs.session_model(family, model)  # the family's named default for a task without a model
    assert runs == (model if model is not None or family == "google" else "gpt-6.2-sol")
    assert entry["model_id_pref"] == runs  # never the owner's default of the first program
    assert entry.get("model_required", False) is (runs is not None)
    assert entry["access"]["kind"] == "api_key"
    # the runner: no catalog of the first program, no choice of its own
    found = runner_desired.parse(entry)
    assert found.program is not None
    order = orders.parse(entry["access"])
    choice = ordered._served(SimpleNamespace(catalog=None), found, order)
    assert (choice.access, choice.model_id) == ("api_key", programs.session_model(family, model))
    form = runner_relay.placeholder("api_key", {"models_allowed": ordered.models_allowed(None, found, "api_key")})
    assert form["models_allowed"] == entry["program"]["models_allowed"]
    assert runner_desired.program_fields(found) == {"agent_program": program, "tools": programs.state_tools(program)}
    # the guest: its gateway admits exactly the family's models (`relay_gateway.through_relay`)
    grant = Grant(
        "g", session, "https://relay.example/relay/v1", "gemini" if family == "google" else "openai-responses", "t" * 43
    )
    policy = parse_credential(credential_body(grant, form)).policy
    for item in programs.FAMILY_MODELS[family]:
        assert policy.context_window(item.model_id) == item.context_window
    assert policy.context_window(FIRST_MODEL) is None
    other = "gpt-5.2-codex" if family == "google" else "gemini-4-neon-high"
    assert policy.context_window(other) is None


def test_a_main_session_of_the_second_program_on_a_subscription_runs_the_default_its_login_runs(keys: Keys) -> None:
    """The start of the bug of 2026-12-28: a main session of the second program on the owner's subscription login,
    whose task names no model, is bound to the family's default, which every kind runs - also while its task names the
    model the login refuses. The hub's device state names it with a list without the refused model, and the runner
    starts the session on exactly that model."""
    desk = _desk(keys)
    _obeying(keys, combinations.RUNTIME_FEATURES["codex-app-server"])
    assert _put(keys, CODEX_LOGIN).status_code == 200
    _record(keys, keys.bill.scene.writer.id, "openai_subscription")
    task, session = desk.started()
    assert _order(keys, session)[:2] == ("subscription", "own")  # the choice: the owner's own login
    for named in (None, "gpt-5.2-codex"):
        keys.execute("UPDATE hub.task SET model_id = %s WHERE id = %s", named, task)
        [entry] = [item for item in keys.state(keys.device)["sessions"] if item["session_id"] == session]
        assert entry["program"]["model_id"] == "gpt-6.2-sol", named
        assert (entry["model_id_pref"], entry["model_required"]) == ("gpt-6.2-sol", True)
        assert [item["model_id"] for item in entry["program"]["models_allowed"]] == ["gpt-6.2-sol", "gpt-6.3-astra"]
        # the binding: the runner starts the session on the hub's model, on the ordered access
        found = runner_desired.parse(entry)
        choice = ordered._served(SimpleNamespace(catalog=None), found, orders.parse(entry["access"]))
        assert (choice.access, choice.model_id) == ("subscription", "gpt-6.2-sol")


def _limited(keys: Keys, monkeypatch: pytest.MonkeyPatch, combination: dict[str, str] = GOOGLE_KEY) -> tuple[str, str]:
    """A started session of a task pinned to `combination` (the third program by default) that runs as it is."""
    desk = _desk(keys)
    _pooled(keys)
    assert _put(keys, combination).status_code == 200
    if combination["provider_family"] == "openai":
        _record(keys, keys.bill.scene.writer.id, "openai_api_key")  # the owner's own record under `CK`
    program = combination["agent_program"]
    _relay_ready(keys, monkeypatch, combinations.RUNTIME_FEATURES[program], relay.RUNNER_FEATURE)
    _platform(monkeypatch)
    task, session = desk.started()
    assert _order(keys, session)[0] == "api_key"  # runs as it is
    return task, session


def _failed(detail: str) -> dict[str, Any]:
    return {"trigger": "start", "reason": "combination_unavailable", "detail": detail}


PROFILE = '{"name": "review", "operations": [], "reads": "task"}'


def test_a_session_with_a_rights_profile_is_refused_with_profile(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    task, session = _limited(keys, monkeypatch)
    keys.execute("UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", PROFILE, task)
    _decide(keys, session, T0)
    assert _order(keys, session) == (None, None, None, _failed("profile"))


def test_a_re_placement_that_restores_a_checkpoint_is_refused_with_restore(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    _task, session = _limited(keys, monkeypatch)
    keys.execute("UPDATE hub.session SET failover_of = id WHERE id = %s", session)
    _decide(keys, session, T0)
    assert _order(keys, session) == (None, None, None, _failed("restore"))
    assert combinations.limit("antigravity-cli", depth=0, profile=False, continues=True) == "restore"


def _task_row(keys: Keys, task: str) -> Any:
    """The task's fields `_combination_refusal` reads for the review decision of ADR-1882: ID, owner, organization and
    workgroup."""
    ((owner, org, wg),) = keys.rows("SELECT owner_id, org_id, wg_id FROM hub.task WHERE id = %s", task)
    return SimpleNamespace(id=task, owner_id=owner, org_id=org, wg_id=wg)


def _subagent_request(model: str | None) -> Any:
    """A `subagent.request` registration without a rights profile (no review subagent of ADR-1882)."""
    return SimpleNamespace(type="subagent.request", child_model=model, child_profile=None, operation_id=None)


def test_a_subagent_request_is_rejected_before_any_child(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> None:
    task, _session = _limited(keys, monkeypatch)
    request = _subagent_request(None)
    with keys.hub.pool.connection() as connection:
        refused = register._combination_refusal(connection, request, _task_row(keys, task))
    assert refused == ("rejected", "combination_unavailable")
    assert combinations.limit("antigravity-cli", depth=1, profile=True, continues=True) == "subagents"


def test_the_second_program_runs_a_rights_profile_and_a_re_placement(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner's decision of 2026-12-14 (ADR-1027): a session of the second program with a rights profile and its
    successor that restores a checkpoint get their access as the first program's would - no detail, no refusal."""
    task, session = _limited(keys, monkeypatch, CODEX_KEY)
    keys.execute("UPDATE hub.task SET agent_profile = %s::jsonb WHERE id = %s", PROFILE, task)
    keys.execute("UPDATE hub.session SET failover_of = id WHERE id = %s", session)
    _decide(keys, session, T0)
    kind, _source, _key, cause = _order(keys, session)
    assert kind == "api_key"
    assert (cause or {}).get("reason") is None  # no `combination_unavailable`, no detail


def test_a_subagent_request_of_the_second_program_reaches_its_model_check(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `subagent.request` of a task pinned to the second program is no `combination_unavailable` any more: the child
    is a session of the same program at depth + 1, and only a model outside the combination is refused."""
    task, _session = _limited(keys, monkeypatch, CODEX_KEY)
    row = _task_row(keys, task)
    with keys.hub.pool.connection() as connection:
        for model, refused in ((None, None), ("gpt-5.2-codex", None), (FIRST_MODEL, ("rejected", "params_invalid"))):
            assert register._combination_refusal(connection, _subagent_request(model), row) == refused


@pytest.mark.parametrize(
    ("program", "depth", "profile", "continues", "found"),
    [
        ("claude-code", 1, True, True, None),
        ("codex-app-server", 0, False, False, None),
        ("codex-app-server", 2, True, True, None),
        ("codex-app-server", 0, True, False, None),
        ("codex-app-server", 0, False, True, None),
        ("antigravity-cli", 2, False, False, "subagents"),
        ("antigravity-cli", 0, True, True, "profile"),
        ("antigravity-cli", 0, False, True, "restore"),
        ("antigravity-cli", 0, False, False, None),
    ],
)
def test_what_the_third_program_does_not_run_yet(
    program: str, depth: int, profile: bool, continues: bool, found: str | None
) -> None:
    assert combinations.limit(program, depth=depth, profile=profile, continues=continues) == found
    assert set(combinations.LIMITED) <= set(combinations.DETAILS)
    assert {"claude-code", "codex-app-server"} == combinations.FULL_PROGRAMS
